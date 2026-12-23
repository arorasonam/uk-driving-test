"""Local loopback proxy bridge and IP rotator for UK 4G/5G or rotating proxies."""
import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import secrets
import select
import socket
import socketserver
import ssl
import struct
import threading
import time
from typing import Literal, Optional
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class ProxyConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra='forbid', str_strip_whitespace=True)

    enabled: bool = True
    protocol: Literal['http', 'https', 'socks5'] = 'http'
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    username: str = ''
    password: SecretStr = Field(default=SecretStr(''), repr=False)
    rotate_url: str = Field(default='', repr=False)
    backup_rotate_urls: list[str] = Field(default_factory=list, repr=False)
    rotate_method: Literal['GET', 'POST'] = 'GET'
    rotate_timeout: float = Field(default=20.0, gt=0, le=120)
    rotate_settle_seconds: float = Field(default=1.5, ge=0, le=30)
    session_template: str = ''
    report_ip: Optional[bool] = None

    @field_validator('host')
    @classmethod
    def valid_host(cls, value):
        if any(ch.isspace() for ch in value):
            raise ValueError('Proxy host must not contain whitespace')
        return value

    @field_validator('rotate_url')
    @classmethod
    def valid_rotate_url(cls, value):
        if not value:
            return ''
        return _validate_http_url(value, 'rotate_url')

    @field_validator('backup_rotate_urls')
    @classmethod
    def valid_backup_rotate_urls(cls, values):
        return [_validate_http_url(value, 'backup_rotate_urls') for value in values if value]

    @field_validator('session_template')
    @classmethod
    def valid_session_template(cls, value):
        if value and '{session}' not in value:
            raise ValueError('session_template must contain {session}')
        return value


def load_proxy_config(path):
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict):
            raise ValueError('Proxy config must be a JSON object')
        return ProxyConfig.model_validate(raw)
    except OSError:
        raise RuntimeError(f'Cannot read proxy config: {path.name}') from None
    except Exception as error:
        raise RuntimeError(f'Invalid proxy config ({path.name}): {error}') from None


def _validate_http_url(value, field_name):
    parsed = urlsplit(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError(f'{field_name} must be an http:// or https:// URL')
    return value


def _safe_error_reason(error):
    raw = getattr(error, 'reason', error)
    text = str(raw).strip() or type(error).__name__
    text = re.sub(r'\?[^\s\'"]*', '?...', text)
    return text[:120]


def _redacted_url(url):
    parsed = urlsplit(url)
    return f'{parsed.scheme}://{parsed.netloc}' if parsed.netloc else 'rotate endpoint'


def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def lookup_public_ip(proxy_url=None, timeout=4.0):
    handler = ProxyHandler({'http': proxy_url, 'https': proxy_url} if proxy_url else {})
    opener = build_opener(handler, HTTPSHandler(context=_ssl_context()))
    for probe_url in ('https://api.ipify.org', 'http://api.ipify.org'):
        try:
            req = Request(probe_url, headers={'User-Agent': 'curl/8.0', 'Accept': '*/*'})
            with opener.open(req, timeout=timeout) as response:
                ip = response.read(64).decode('utf-8', errors='ignore').strip()
                if ip and len(ip) <= 45 and ' ' not in ip and '<' not in ip:
                    return ip
        except Exception:
            continue
    return ''


def verify_proxy_connection(config: ProxyConfig, timeout=6.0, target_host='driverpracticaltest.dvsa.gov.uk'):
    """Fail fast with a sanitized reason if the upstream proxy rejects or drops DVSA tunnels."""
    username = config.session_template.replace('{session}', '1') if config.session_template else config.username
    sock = None
    try:
        if config.protocol == 'socks5':
            sock = _socks5_connect(config.host, config.port, target_host, 443, username, config.password.get_secret_value(), timeout=timeout)
        else:
            sock, _, head = _http_upstream_connect_with_head(config, username, target_host, 443, timeout=timeout)
            if b'x-proxy-simulated: true' in head.lower():
                raise RuntimeError('Proxy node is SIMULATED (does not change your real external IP). Configure a real UK upstream/mobile node instead.')
    except socket.gaierror:
        raise RuntimeError(f'Cannot resolve proxy host {config.host} (check Mac DNS or use the proxy server numeric IP).') from None
    except (OSError, ValueError, ConnectionError) as error:
        detail = _safe_error_reason(error)
        raise RuntimeError(f'Upstream proxy {config.host}:{config.port} failed ({detail}). Check if proxy is active and credentials are valid.') from None
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _parse_rotate_response(body):
    text = body.decode('utf-8', errors='ignore').strip() if body else ''
    if not text:
        return '', ''
    try:
        data = json.loads(text)
    except ValueError:
        return '', ''
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return '', ''
    status = str(data.get('status', '')).strip().lower()
    err = data.get('error')
    if data.get('simulated') is True:
        return 'Proxy node is SIMULATED (no real IP change). Configure a real UK upstream/mobile node.', ''
    if status in ('err', 'error', 'fail', 'failed') or data.get('ok') is False or data.get('success') is False or err:
        detail = data.get('message') or err or status or 'rotate rejected'
        detail = re.sub(r'\?[^\s\'"]*', '?...', str(detail).strip())[:120]
        return detail, ''
    for key in ('new_ip', 'ip', 'proxy_ip'):
        candidate = str(data.get(key, '')).strip()
        if candidate and len(candidate) <= 45 and ' ' not in candidate:
            return '', candidate
    return '', ''


def _trigger_rotate_url_with_details(config, opener=None):
    urls = list(dict.fromkeys(u for u in (config.rotate_url, *config.backup_rotate_urls) if u))
    if not urls:
        return '', ''
    opener = opener or build_opener(ProxyHandler({}), HTTPSHandler(context=_ssl_context()))
    failures = []
    for url in urls:
        request = Request(
            url,
            method=config.rotate_method,
            headers={'User-Agent': 'curl/8.0', 'Accept': '*/*'},
        )
        try:
            with opener.open(request, timeout=config.rotate_timeout) as response:
                status = getattr(response, 'status', 200)
                if not 200 <= status < 300:
                    failures.append(f'{_redacted_url(url)}: HTTP {status}')
                    continue
                read_fn = getattr(response, 'read', None)
                body = read_fn(16384) if callable(read_fn) else b''
                error_detail, reported_ip = _parse_rotate_response(body)
                if error_detail:
                    failures.append(f'{_redacted_url(url)}: {error_detail}')
                    continue
        except HTTPError as error:
            failures.append(f'{_redacted_url(url)}: HTTP {error.code}')
            continue
        except (URLError, TimeoutError, OSError) as error:
            failures.append(f'{_redacted_url(url)}: {_safe_error_reason(error)}')
            continue
        if config.rotate_settle_seconds > 0:
            time.sleep(config.rotate_settle_seconds)
        return _redacted_url(url), reported_ip
    raise RuntimeError(f'Proxy rotate failed ({"; ".join(failures)}).') from None


def trigger_rotate_url(config, opener=None):
    endpoint, _ = _trigger_rotate_url_with_details(config, opener=opener)
    return endpoint


def _recv_exact(sock, size):
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise ConnectionError('Unexpected EOF from upstream proxy')
        buf.extend(chunk)
    return bytes(buf)


def _read_http_head(sock):
    buf = bytearray()
    while b'\r\n\r\n' not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > 65536:
            raise ValueError('HTTP header too large')
    head, _, rest = bytes(buf).partition(b'\r\n\r\n')
    return head, rest


def _socks5_connect(proxy_host, proxy_port, target_host, target_port, username, password, timeout=30.0):
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        if username or password:
            sock.sendall(b'\x05\x02\x00\x02')
        else:
            sock.sendall(b'\x05\x01\x00')
        ver, method = _recv_exact(sock, 2)
        if ver != 5 or method == 0xFF:
            raise ConnectionError('SOCKS5 proxy rejected authentication methods')
        if method == 0x02:
            u = username.encode('utf-8')
            p = password.encode('utf-8')
            if len(u) > 255 or len(p) > 255:
                raise ValueError('SOCKS5 credentials exceed 255 bytes')
            sock.sendall(b'\x01' + bytes([len(u)]) + u + bytes([len(p)]) + p)
            auth_ver, status = _recv_exact(sock, 2)
            if auth_ver != 1 or status != 0:
                raise ConnectionError('SOCKS5 proxy authentication failed')
        host_bytes = target_host.encode('idna')
        if len(host_bytes) > 255:
            raise ValueError('Target hostname exceeds 255 bytes')
        sock.sendall(b'\x05\x01\x00\x03' + bytes([len(host_bytes)]) + host_bytes + struct.pack('>H', target_port))
        reply_ver, rep, _, atyp = _recv_exact(sock, 4)
        if reply_ver != 5 or rep != 0:
            raise ConnectionError(f'SOCKS5 CONNECT failed (code {rep})')
        if atyp == 1:
            _recv_exact(sock, 6)
        elif atyp == 3:
            name_len = _recv_exact(sock, 1)[0]
            _recv_exact(sock, name_len + 2)
        elif atyp == 4:
            _recv_exact(sock, 18)
        else:
            raise ConnectionError('Unsupported SOCKS5 reply address type')
        return sock
    except Exception:
        sock.close()
        raise


def _http_upstream_connect_with_head(config, username, target_host, target_port, timeout=30.0):
    sock = socket.create_connection((config.host, config.port), timeout=timeout)
    try:
        if config.protocol == 'https':
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=config.host)
        lines = [
            f'CONNECT {target_host}:{target_port} HTTP/1.1',
            f'Host: {target_host}:{target_port}',
            'Proxy-Connection: Keep-Alive',
        ]
        password = config.password.get_secret_value()
        if username or password:
            token = base64.b64encode(f'{username}:{password}'.encode('utf-8')).decode('ascii')
            lines.append(f'Proxy-Authorization: Basic {token}')
        sock.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1'))
        head, rest = _read_http_head(sock)
        status_line = head.split(b'\r\n', 1)[0].decode('latin-1', errors='replace')
        parts = status_line.split(' ', 2)
        if len(parts) < 2 or not parts[1].startswith('200'):
            raise ConnectionError(f'Upstream proxy rejected CONNECT ({status_line})')
        return sock, rest, head
    except Exception:
        sock.close()
        raise


def _http_upstream_connect(config, username, target_host, target_port, timeout=30.0):
    sock, rest, _ = _http_upstream_connect_with_head(config, username, target_host, target_port, timeout=timeout)
    return sock, rest


class _ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class LocalProxyBridge:
    """Loopback HTTP proxy that forwards Chrome traffic to an upstream HTTP/HTTPS/SOCKS5 proxy."""

    def __init__(self, config: ProxyConfig, rotate_opener=None, ip_lookup=None):
        self.config = config
        self.rotate_opener = rotate_opener
        if ip_lookup is not None:
            self.ip_lookup = ip_lookup
        elif config.report_ip is True:
            self.ip_lookup = lookup_public_ip
        elif config.report_ip is False or config.host in ('127.0.0.1', 'localhost', '::1'):
            self.ip_lookup = None
        else:
            self.ip_lookup = lookup_public_ip
        self._lock = threading.Lock()
        self._session_counter = 1
        self._last_ip = None
        self._active_tunnels = set()
        self._server = None
        self._control_server = None
        self._threads = []
        self.control_token = secrets.token_urlsafe(24)

    @property
    def port(self):
        return self._server.server_address[1] if self._server else None

    @property
    def control_port(self):
        return self._control_server.server_address[1] if self._control_server else None

    @property
    def control_url(self):
        return f'http://127.0.0.1:{self.control_port}/rotate' if self._control_server else None

    @property
    def proxy_url(self):
        return f'http://127.0.0.1:{self.port}' if self._server else None

    def current_username(self):
        with self._lock:
            if self.config.session_template:
                return self.config.session_template.replace('{session}', str(self._session_counter))
            return self.config.username

    def _register_pair(self, client_sock, upstream_sock):
        with self._lock:
            self._active_tunnels.add(client_sock)
            self._active_tunnels.add(upstream_sock)

    def _unregister_pair(self, client_sock, upstream_sock):
        with self._lock:
            self._active_tunnels.discard(client_sock)
            self._active_tunnels.discard(upstream_sock)

    def close_active_tunnels(self):
        with self._lock:
            sockets = list(self._active_tunnels)
            self._active_tunnels.clear()
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def current_public_ip(self):
        if self.ip_lookup is None or not self.proxy_url:
            return ''
        ip = self.ip_lookup(self.proxy_url)
        if ip and self._last_ip is None:
            self._last_ip = ip
        return ip

    def rotate(self):
        prev_ip = self._last_ip
        if prev_ip is None and self.ip_lookup is not None:
            prev_ip = self.current_public_ip()
        self.close_active_tunnels()
        details = []
        reported_ip = ''
        if self.config.session_template:
            with self._lock:
                self._session_counter += 1
                session = self._session_counter
            details.append(f'session #{session}')
        if self.config.rotate_url:
            endpoint, reported_ip = _trigger_rotate_url_with_details(self.config, opener=self.rotate_opener)
            details.append(endpoint)
        if not details:
            raise RuntimeError('Proxy config has neither rotate_url nor session_template configured.')
        if self.config.report_ip is True:
            ip = self.current_public_ip() or reported_ip
        else:
            ip = reported_ip or self.current_public_ip()
        if ip:
            self._last_ip = ip
            if prev_ip and ip != prev_ip:
                details.append(f'IP: {ip} (changed from {prev_ip})')
            elif prev_ip and ip == prev_ip:
                details.append(f'IP: {ip} (SAME IP as previous!)')
            else:
                details.append(f'IP: {ip}')
        elif self.ip_lookup is not None:
            details.append('IP: lookup failed')
        return f'UK proxy ({", ".join(details)})'

    def start(self):
        bridge = self

        class ProxyHandlerImpl(socketserver.BaseRequestHandler):
            def handle(self):
                client_sock = self.request
                client_sock.settimeout(30.0)
                upstream_sock = None
                try:
                    head, rest = _read_http_head(client_sock)
                    if not head:
                        return
                    raw_lines = head.split(b'\r\n')
                    request_line = raw_lines[0].decode('latin-1', errors='replace')
                    parts = request_line.split(' ')
                    if len(parts) < 3:
                        return
                    method, target, version = parts[0], parts[1], parts[2]
                    username = bridge.current_username()
                    password = bridge.config.password.get_secret_value()

                    if method.upper() == 'CONNECT':
                        host, _, port_str = target.rpartition(':')
                        if not host or not port_str.isdigit():
                            client_sock.sendall(b'HTTP/1.1 400 Bad Request\r\n\r\n')
                            return
                        host = host.strip('[]')
                        target_port = int(port_str)
                        if bridge.config.protocol == 'socks5':
                            upstream_sock = _socks5_connect(
                                bridge.config.host, bridge.config.port, host, target_port, username, password
                            )
                            upstream_rest = b''
                        else:
                            upstream_sock, upstream_rest = _http_upstream_connect(
                                bridge.config, username, host, target_port
                            )
                        client_sock.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
                        if rest:
                            upstream_sock.sendall(rest)
                        if upstream_rest:
                            client_sock.sendall(upstream_rest)
                        self._relay(client_sock, upstream_sock)
                    else:
                        parsed = urlsplit(target)
                        if not parsed.hostname:
                            client_sock.sendall(b'HTTP/1.1 400 Bad Request\r\n\r\n')
                            return
                        target_port = parsed.port or (443 if parsed.scheme == 'https' else 80)
                        filtered_headers = []
                        for raw in raw_lines[1:]:
                            text = raw.decode('latin-1', errors='replace')
                            lower = text.split(':', 1)[0].strip().casefold()
                            if lower in ('proxy-authorization', 'proxy-connection'):
                                continue
                            filtered_headers.append(text)
                        if bridge.config.protocol == 'socks5':
                            upstream_sock = _socks5_connect(
                                bridge.config.host, bridge.config.port, parsed.hostname, target_port, username, password
                            )
                            rel_path = parsed.path or '/'
                            if parsed.query:
                                rel_path += '?' + parsed.query
                            out_head = f'{method} {rel_path} {version}\r\n' + '\r\n'.join(filtered_headers) + '\r\n\r\n'
                            upstream_sock.sendall(out_head.encode('latin-1') + rest)
                        else:
                            upstream_sock = socket.create_connection((bridge.config.host, bridge.config.port), timeout=30.0)
                            if bridge.config.protocol == 'https':
                                upstream_sock = ssl.create_default_context().wrap_socket(
                                    upstream_sock, server_hostname=bridge.config.host
                                )
                            if username or password:
                                token = base64.b64encode(f'{username}:{password}'.encode('utf-8')).decode('ascii')
                                filtered_headers.append(f'Proxy-Authorization: Basic {token}')
                            filtered_headers.append('Proxy-Connection: Close')
                            out_head = f'{method} {target} {version}\r\n' + '\r\n'.join(filtered_headers) + '\r\n\r\n'
                            upstream_sock.sendall(out_head.encode('latin-1') + rest)
                        self._relay(client_sock, upstream_sock)
                except (OSError, ValueError, ConnectionError):
                    try:
                        if upstream_sock is None:
                            client_sock.sendall(b'HTTP/1.1 502 Bad Gateway\r\n\r\n')
                    except OSError:
                        pass
                finally:
                    if upstream_sock is not None:
                        bridge._unregister_pair(client_sock, upstream_sock)
                        try:
                            upstream_sock.close()
                        except OSError:
                            pass
                    try:
                        client_sock.close()
                    except OSError:
                        pass

            def _relay(self, client_sock, upstream_sock):
                bridge._register_pair(client_sock, upstream_sock)
                client_sock.settimeout(None)
                upstream_sock.settimeout(None)
                sockets = [client_sock, upstream_sock]
                while sockets:
                    readable, _, errored = select.select(sockets, [], sockets, 30.0)
                    if errored:
                        return
                    if not readable:
                        continue
                    for src in readable:
                        dst = upstream_sock if src is client_sock else client_sock
                        data = src.recv(65536)
                        if not data:
                            return
                        dst.sendall(data)

        class ControlHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path != '/ip':
                    self.send_response(404)
                    self.end_headers()
                    return
                auth = self.headers.get('Authorization', '')
                if auth != f'Bearer {bridge.control_token}':
                    self.send_response(403)
                    self.end_headers()
                    return
                payload = json.dumps({'ok': True, 'ip': bridge._last_ip or ''}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):
                if self.path != '/rotate':
                    self.send_response(404)
                    self.end_headers()
                    return
                auth = self.headers.get('Authorization', '')
                if auth != f'Bearer {bridge.control_token}':
                    self.send_response(403)
                    self.end_headers()
                    return
                try:
                    label = bridge.rotate()
                    payload = json.dumps({'ok': True, 'label': label, 'ip': bridge._last_ip or ''}).encode('utf-8')
                    self.send_response(200)
                except Exception as error:
                    payload = json.dumps({'ok': False, 'error': str(error)}).encode('utf-8')
                    self.send_response(502)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = _ThreadingTCPServer(('127.0.0.1', 0), ProxyHandlerImpl)
        self._control_server = HTTPServer(('127.0.0.1', 0), ControlHandler)
        for srv in (self._server, self._control_server):
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self):
        self.close_active_tunnels()
        for srv in (self._server, self._control_server):
            if srv is not None:
                try:
                    srv.shutdown()
                    srv.server_close()
                except OSError:
                    pass
        self._server = None
        self._control_server = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.stop()


class ProxyRotator:
    """Rotates UK proxy IP via a LocalProxyBridge, control URL, or direct rotate_url."""

    is_proxy = True

    def __init__(self, bridge: LocalProxyBridge = None, config: ProxyConfig = None,
                 control_url: str = '', control_token: str = '', opener=None):
        self.bridge = bridge
        self.config = config
        self.control_url = control_url
        self.control_token = control_token
        self.opener = opener
        self.last_ip = ''

    @staticmethod
    def _extract_ip_from_label(label):
        match = re.search(r'\bIP:\s*([^\s),]+)', label or '')
        if not match:
            return ''
        ip = match.group(1).strip()
        return '' if ip.lower() in ('lookup', 'unknown', 'none') else ip

    def current_ip(self):
        if self.last_ip:
            return self.last_ip
        if self.bridge is not None and self.bridge._last_ip:
            self.last_ip = self.bridge._last_ip
            return self.last_ip
        if self.control_url:
            ip_url = self.control_url[:-len('/rotate')] + '/ip' if self.control_url.endswith('/rotate') else ''
            if ip_url:
                opener = self.opener or build_opener(ProxyHandler({}))
                req = Request(ip_url, method='GET', headers={'Authorization': f'Bearer {self.control_token}'})
                try:
                    with opener.open(req, timeout=5) as response:
                        data = json.loads(response.read(8192).decode('utf-8'))
                        ip = str(data.get('ip') or '').strip()
                        if ip:
                            self.last_ip = ip
                            return ip
                except Exception:
                    pass
        return ''

    def switch(self):
        if self.bridge is not None:
            label = self.bridge.rotate()
            self.last_ip = self.bridge._last_ip or self._extract_ip_from_label(label)
            return label
        if self.control_url:
            opener = self.opener or build_opener(ProxyHandler({}))
            request = Request(
                self.control_url,
                method='POST',
                headers={'Authorization': f'Bearer {self.control_token}'},
            )
            try:
                with opener.open(request, timeout=30) as response:
                    data = json.loads(response.read(65536).decode('utf-8'))
                    if not data.get('ok'):
                        raise RuntimeError(data.get('error') or 'Proxy rotation failed.')
                    label = data.get('label') or 'UK proxy'
                    self.last_ip = str(data.get('ip') or '').strip() or self._extract_ip_from_label(label)
                    return label
            except HTTPError as error:
                detail = ''
                try:
                    detail = json.loads(error.read(65536).decode('utf-8')).get('error', '')
                except Exception:
                    pass
                raise RuntimeError(detail or f'Proxy control endpoint returned HTTP {error.code}.') from None
            except (URLError, TimeoutError, OSError, ValueError):
                raise RuntimeError('Could not reach local proxy control endpoint.') from None
        if self.config is not None and self.config.rotate_url:
            endpoint, reported_ip = _trigger_rotate_url_with_details(self.config, opener=self.opener)
            self.last_ip = reported_ip
            return f'UK proxy ({endpoint}, IP: {reported_ip})' if reported_ip else f'UK proxy ({endpoint})'
        raise RuntimeError('No proxy bridge, control URL, or rotate_url is configured.')
