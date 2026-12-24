import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import socket
import socketserver
import struct
import threading
from types import SimpleNamespace

import pytest

from testflow.automation import Workflow
from testflow.cli import build_ip_rotator, parser
from testflow.excel import load_candidates, load_centres
from testflow.models import InputError
from testflow.proxy import LocalProxyBridge, ProxyConfig, ProxyRotator, load_proxy_config
from testflow.server import serve

ROOT = Path(__file__).resolve().parents[1]


def test_proxy_config_validation_and_redaction(tmp_path):
    cfg_path = tmp_path / 'proxy.json'
    cfg_path.write_text(json.dumps({
        'enabled': True,
        'protocol': 'http',
        'host': 'uk.example.com',
        'port': 8080,
        'username': 'u1',
        'password': 'secret-password',
        'rotate_url': 'https://api.example.com/reset?token=supersecret',
        'rotate_settle_seconds': 0,
    }), encoding='utf-8')
    cfg = load_proxy_config(cfg_path)
    assert cfg.port == 8080
    assert 'secret-password' not in repr(cfg)
    assert 'supersecret' not in repr(cfg)

    bad_path = tmp_path / 'bad.json'
    bad_path.write_text(json.dumps({'host': 'uk.example.com', 'port': 8080, 'session_template': 'nosess'}), encoding='utf-8')
    with pytest.raises(RuntimeError):
        load_proxy_config(bad_path)


def test_local_proxy_bridge_http_connect_auth_and_rotate_url():
    received_auth = []
    rotate_hits = []

    class FakeUpstreamHandler(socketserver.BaseRequestHandler):
        def handle(self):
            raw = self.request.recv(4096)
            text = raw.decode('latin-1', errors='replace')
            for line in text.split('\r\n'):
                if line.lower().startswith('proxy-authorization:'):
                    received_auth.append(line.split(':', 1)[1].strip())
            self.request.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
            data = self.request.recv(4096)
            if data:
                self.request.sendall(b'ECHO:' + data)

    class RotateHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            rotate_hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'ok')

    upstream = socketserver.ThreadingTCPServer(('127.0.0.1', 0), FakeUpstreamHandler)
    upstream.daemon_threads = True
    rotate_srv = HTTPServer(('127.0.0.1', 0), RotateHandler)
    t1 = threading.Thread(target=upstream.serve_forever, daemon=True)
    t2 = threading.Thread(target=rotate_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()

    try:
        cfg = ProxyConfig(
            protocol='http',
            host='127.0.0.1',
            port=upstream.server_address[1],
            username='ukuser',
            password='ukpass',
            rotate_url=f'http://127.0.0.1:{rotate_srv.server_address[1]}/reset?token=secret_tok',
            rotate_settle_seconds=0.0,
        )
        with LocalProxyBridge(cfg) as bridge:
            sock = socket.create_connection(('127.0.0.1', bridge.port), timeout=5)
            sock.sendall(b'CONNECT driverpracticaltest.dvsa.gov.uk:443 HTTP/1.1\r\nHost: driverpracticaltest.dvsa.gov.uk:443\r\n\r\n')
            resp = sock.recv(4096)
            assert b'200 Connection Established' in resp
            sock.sendall(b'PING')
            assert sock.recv(4096) == b'ECHO:PING'
            sock.close()

            rotator = ProxyRotator(control_url=bridge.control_url, control_token=bridge.control_token)
            label = rotator.switch()
            assert 'secret_tok' not in label
            assert f'127.0.0.1:{rotate_srv.server_address[1]}' in label
            assert rotate_hits == ['/reset?token=secret_tok']

        expected = 'Basic ' + base64.b64encode(b'ukuser:ukpass').decode('ascii')
        assert received_auth == [expected]
    finally:
        upstream.shutdown()
        upstream.server_close()
        rotate_srv.shutdown()
        rotate_srv.server_close()


def test_local_proxy_bridge_socks5_session_rotation():
    seen_users = []

    class FakeSocks5Handler(socketserver.BaseRequestHandler):
        def handle(self):
            ver, nmethods = self.request.recv(2)
            methods = self.request.recv(nmethods)
            assert ver == 5 and 2 in methods
            self.request.sendall(b'\x05\x02')
            auth_ver = self.request.recv(1)[0]
            ulen = self.request.recv(1)[0]
            user = self.request.recv(ulen).decode('utf-8')
            plen = self.request.recv(1)[0]
            pwd = self.request.recv(plen).decode('utf-8')
            assert auth_ver == 1 and pwd == 'p123'
            seen_users.append(user)
            self.request.sendall(b'\x01\x00')
            head = self.request.recv(4)
            assert head[1] == 1 and head[3] == 3
            hlen = self.request.recv(1)[0]
            _ = self.request.recv(hlen + 2)
            self.request.sendall(b'\x05\x00\x00\x01\x7f\x00\x00\x01\x01\xbb')
            payload = self.request.recv(4096)
            if payload:
                self.request.sendall(b'S5:' + payload)

    upstream = socketserver.ThreadingTCPServer(('127.0.0.1', 0), FakeSocks5Handler)
    upstream.daemon_threads = True
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    try:
        cfg = ProxyConfig(
            protocol='socks5',
            host='127.0.0.1',
            port=upstream.server_address[1],
            password='p123',
            session_template='gb-sess-{session}',
            rotate_settle_seconds=0.0,
        )
        with LocalProxyBridge(cfg) as bridge:
            for expected_user in ('gb-sess-1', 'gb-sess-2'):
                sock = socket.create_connection(('127.0.0.1', bridge.port), timeout=5)
                sock.sendall(b'CONNECT driverpracticaltest.dvsa.gov.uk:443 HTTP/1.1\r\nHost: driverpracticaltest.dvsa.gov.uk:443\r\n\r\n')
                assert b'200 Connection Established' in sock.recv(4096)
                sock.sendall(b'HI')
                assert sock.recv(4096) == b'S5:HI'
                sock.close()
                if expected_user == 'gb-sess-1':
                    label = ProxyRotator(bridge=bridge).switch()
                    assert 'session #2' in label
        assert seen_users == ['gb-sess-1', 'gb-sess-2']
    finally:
        upstream.shutdown()
        upstream.server_close()


def test_workflow_emits_proxy_events_on_retry_and_skips_on_positive_flow(monkeypatch):
    from playwright.sync_api import sync_playwright
    from testflow.cli import restrict_network

    centres = load_centres(ROOT / 'input/Driving_Test_Centres.xlsx')
    candidate = load_candidates(ROOT / 'input/Driving_Test_Candidates.xlsx', centres, demo=True)[0]
    selectors = json.loads((ROOT / 'config/selectors.json').read_text())

    rotations = []

    class FakeRotator:
        is_proxy = True

        def switch(self):
            rotations.append(1)
            return f'UK proxy (session #{len(rotations) + 1})'

    with serve() as url, sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            # Positive flow: zero proxy rotations.
            ctx = browser.new_context(timezone_id='Europe/London', service_workers='block')
            restrict_network(ctx, url, 'local')
            page = ctx.new_page()
            events = []
            wf = Workflow(
                page, candidate, centres, selectors,
                lambda s, m: events.append((s, m)),
                stop_at='candidate',
                retry_on_no_match=True,
                wifi_switcher=FakeRotator(),
                wifi_switch_interval=0.01,
            )
            res = wf.run(url)
            assert res['status'] == 'CANDIDATE_DETAILS_COMPLETE'
            assert rotations == []
            assert not any(s == 'SWITCHING_PROXY' for s, _ in events)
            ctx.close()

            # Retry path: triggers SWITCHING_PROXY / PROXY_ROTATED.
            ctx2 = browser.new_context(timezone_id='Europe/London', service_workers='block')
            page2 = ctx2.new_page()
            events2 = []
            fake_now = [10.0]
            monkeypatch.setattr('testflow.automation.time.monotonic', lambda: fake_now[0])
            wf2 = Workflow(
                page2, candidate, centres, selectors,
                lambda s, m: events2.append((s, m)),
                stop_at='candidate',
                retry_on_no_match=True,
                wifi_switcher=FakeRotator(),
                wifi_switch_interval=15.0,
            )
            wf2.in_retry_loop = True
            wf2.last_wifi_switch = 10.0
            fake_now[0] = 26.0
            assert wf2.maybe_switch_wifi() is True
            assert len(rotations) == 1
            assert [s for s, _ in events2] == ['SWITCHING_PROXY', 'PROXY_ROTATED']
            ctx2.close()
        finally:
            browser.close()


def test_cli_and_launcher_proxy_options(tmp_path, monkeypatch):
    cfg_path = tmp_path / 'proxy.json'
    cfg_path.write_text(json.dumps({
        'enabled': True,
        'protocol': 'http',
        'host': '127.0.0.1',
        'port': 9999,
        'rotate_url': 'https://api.example.com/reset?token=t',
    }), encoding='utf-8')

    args = parser().parse_args(['--mode', 'website', '--ip-mode', 'proxy', '--proxy-config', str(cfg_path)])
    rotator, bridge = build_ip_rotator(args)
    try:
        assert isinstance(rotator, ProxyRotator)
        assert bridge is not None
        assert bridge.proxy_url.startswith('http://127.0.0.1:')
    finally:
        if bridge:
            bridge.stop()

    missing_args = parser().parse_args(['--mode', 'website', '--ip-mode', 'proxy', '--proxy-config', str(tmp_path / 'missing.json')])
    with pytest.raises(InputError):
        build_ip_rotator(missing_args)

    from demo_launcher import DemoLauncher
    launcher = object.__new__(DemoLauncher)
    launcher.auto_wifi_switch = SimpleNamespace(get=lambda: True)
    launcher.wifi_interval = SimpleNamespace(get=lambda: '20')
    launcher.ip_mode = SimpleNamespace(get=lambda: 'proxy')
    launcher.proxy_bridge = SimpleNamespace(control_url='http://127.0.0.1:50001/rotate')
    cmd = launcher.website_command()
    assert '--ip-mode' in cmd and cmd[cmd.index('--ip-mode') + 1] == 'proxy'
    assert '--proxy-control-url' in cmd and cmd[cmd.index('--proxy-control-url') + 1] == 'http://127.0.0.1:50001/rotate'


def test_proxy_and_wifi_switch_include_public_ip_when_enabled(monkeypatch):
    from testflow.wifi import WifiSwitcher

    cfg = ProxyConfig(
        protocol='http',
        host='127.0.0.1',
        port=9999,
        session_template='u-{session}',
        rotate_settle_seconds=0.0,
    )
    bridge = LocalProxyBridge(cfg, ip_lookup=lambda proxy_url: '185.10.20.30')
    bridge._server = SimpleNamespace(server_address=('127.0.0.1', 55555))
    label = bridge.rotate()
    assert 'IP: 185.10.20.30' in label

    monkeypatch.setattr('testflow.wifi.sys.platform', 'darwin')
    monkeypatch.setattr('testflow.wifi.wifi_device', lambda: 'en0')
    monkeypatch.setattr('testflow.wifi.wait_for_ipv4', lambda device, timeout=15.0: '192.168.1.5')
    connected = ['NetA']
    monkeypatch.setattr(
        'testflow.wifi.networksetup',
        lambda *a, **kw: f'Current Wi-Fi Network: {connected[0]}' if a[0] == '-getairportnetwork' else connected.__setitem__(0, a[2]),
    )
    monkeypatch.setattr(WifiSwitcher, '_lookup_public_ip', staticmethod(lambda: '82.132.55.10'))
    switcher = WifiSwitcher([('NetA', 'p1'), ('NetB', 'p2')], report_ip=True, chooser=lambda opts: opts[0])
    assert switcher.switch() == 'NetB (IP: 82.132.55.10)'


def test_trigger_rotate_url_falls_back_to_backups_and_redacts_secrets(tmp_path):
    from urllib.error import URLError
    from testflow.proxy import trigger_rotate_url

    seen = []

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, request, timeout=0):
            seen.append((request.full_url, request.headers.get('User-agent')))
            if 'primary.example' in request.full_url:
                raise URLError('connection timed out')
            return FakeResponse()

    cfg = ProxyConfig(
        host='127.0.0.1',
        port=8080,
        rotate_url='https://primary.example/reset?proxy_key=secret1',
        backup_rotate_urls=['https://backup.example/reset?proxy_key=secret2'],
        rotate_settle_seconds=0.0,
    )
    assert 'secret2' not in repr(cfg)
    result = trigger_rotate_url(cfg, opener=FakeOpener())
    assert result == 'https://backup.example'
    assert [url for url, _ in seen] == [
        'https://primary.example/reset?proxy_key=secret1',
        'https://backup.example/reset?proxy_key=secret2',
    ]
    assert all(ua == 'curl/8.0' for _, ua in seen)

    class AlwaysFailOpener:
        def open(self, request, timeout=0):
            raise URLError('SSL handshake failed https://primary.example/?proxy_key=secret1')

    with pytest.raises(RuntimeError) as exc_info:
        trigger_rotate_url(cfg, opener=AlwaysFailOpener())
    msg = str(exc_info.value)
    assert 'secret1' not in msg and 'secret2' not in msg
    assert 'https://primary.example' in msg
    assert 'https://backup.example' in msg


def test_proxy_rotation_logs_ip_change_json_error_and_retry_stats(monkeypatch):
    class JsonResponse:
        def __init__(self, payload, status=200):
            self.status = status
            self._payload = json.dumps(payload).encode('utf-8')

        def read(self, _=None):
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    ips = iter(['10.0.0.1', '10.0.0.2', '10.0.0.2'])

    class RotateApiOpener:
        def open(self, request, timeout=0):
            if 'primary.example' in request.full_url:
                return JsonResponse({'status': 'err', 'message': 'Wait 60 sec'})
            return JsonResponse({'status': 'ok', 'new_ip': '10.0.0.2'})

    cfg = ProxyConfig(
        host='127.0.0.1',
        port=8080,
        rotate_url='https://primary.example/reset?proxy_key=k1',
        backup_rotate_urls=['https://backup.example/reset?proxy_key=k2'],
        rotate_settle_seconds=0.0,
    )
    bridge = LocalProxyBridge(cfg, rotate_opener=RotateApiOpener(), ip_lookup=lambda _: next(ips))
    bridge._server = SimpleNamespace(server_address=('127.0.0.1', 55555))

    first = bridge.rotate()
    assert 'https://backup.example' in first
    assert 'IP: 10.0.0.2 (changed from 10.0.0.1)' in first

    second = bridge.rotate()
    assert 'IP: 10.0.0.2 (SAME IP as previous!)' in second

    class ErrorOnlyOpener:
        def open(self, request, timeout=0):
            return JsonResponse({'status': 'err', 'message': 'Proxy expired'})

    bridge_fail = LocalProxyBridge(cfg, rotate_opener=ErrorOnlyOpener(), ip_lookup=lambda _: '10.0.0.1')
    bridge_fail._server = SimpleNamespace(server_address=('127.0.0.1', 55555))
    with pytest.raises(RuntimeError, match='Wait 60 sec|Proxy expired'):
        bridge_fail.rotate()

    centres = load_centres(ROOT / 'input/Driving_Test_Centres.xlsx')
    candidate = load_candidates(ROOT / 'input/Driving_Test_Candidates.xlsx', centres, demo=True)[0]
    selectors = json.loads((ROOT / 'config/selectors.json').read_text())
    events = []
    fake_now = [100.0]
    monkeypatch.setattr('testflow.automation.time.monotonic', lambda: fake_now[0])
    results = iter([1, RuntimeError('Wait 60 sec')])

    class SwitchingRotator:
        is_proxy = True

        def switch(self):
            val = next(results)
            if isinstance(val, Exception):
                raise val
            return 'UK proxy (https://backup.example, IP: 10.0.0.2 (changed from 10.0.0.1))'

    wf = Workflow(
        SimpleNamespace(is_closed=lambda: False),
        candidate,
        centres,
        selectors,
        lambda s, m: events.append((s, m)),
        retry_on_no_match=True,
        wifi_switcher=SwitchingRotator(),
        wifi_switch_interval=15.0,
    )
    wf.in_retry_loop = True
    wf.last_wifi_switch = 100.0
    wf.show_more_clicks = 3
    wf.show_more_retries_count = 2
    wf.find_centre_retry_count = 1
    fake_now[0] = 122.5
    assert wf.maybe_switch_wifi() is True
    fake_now[0] = 140.0
    assert wf.maybe_switch_wifi() is False

    assert events[0][0] == 'SWITCHING_PROXY' and '22.5s on current connection' in events[0][1]
    assert events[1][0] == 'PROXY_ROTATED' and 'Switches worked: 1/1' in events[1][1]
    assert 'Show more clicks: 3' in events[1][1] and 'Show more retries: 2' in events[1][1]
    assert events[3][0] == 'PROXY_ROTATE_FAILED' and 'Switches worked: 1/2, failed: 1' in events[3][1]


def test_slow_cooldown_proxy_paces_requests_and_retries_cooldown(monkeypatch):
    centres = load_centres(ROOT / 'input/Driving_Test_Centres.xlsx')
    candidate = load_candidates(ROOT / 'input/Driving_Test_Candidates.xlsx', centres, demo=True)[0]
    selectors = json.loads((ROOT / 'config/selectors.json').read_text())

    fake_now = [100.0]
    monkeypatch.setattr('testflow.automation.time.monotonic', lambda: fake_now[0])

    outcomes = iter([RuntimeError('http://81.200.155.214: Already change IP, please wait'), 'UK proxy (IP: 2.2.2.2 (changed from 1.1.1.1))'])
    events = []

    class CooldownRotator:
        is_proxy = True

        def switch(self):
            val = next(outcomes)
            if isinstance(val, Exception):
                raise val
            return val

    class FakePage:
        def is_closed(self):
            return False

        def wait_for_timeout(self, ms):
            fake_now[0] += ms / 1000.0

    wf = Workflow(
        FakePage(),
        candidate,
        centres,
        selectors,
        lambda s, m: events.append((s, m)),
        retry_on_no_match=True,
        wifi_switcher=CooldownRotator(),
        wifi_switch_interval=60.0,
    )
    wf.check_stop_conditions = lambda read_timeout=None: ''
    wf.guard = lambda: ''
    wf.last_wifi_switch = 100.0
    wf.requests_on_current_ip = 5
    fake_now[0] = 120.0

    wf._pace_proxy_search()
    assert fake_now[0] >= 163.0
    assert any(s == 'PACING_PROXY' for s, _ in events)
    assert any(s == 'PROXY_COOLDOWN_WAIT' for s, _ in events)
    assert any(s == 'PROXY_ROTATED' and 'Switches worked: 1/1' in m for s, m in events)
    assert wf.requests_on_current_ip == 0


def test_verify_proxy_connection_and_reported_ip_skips_extra_lookup():
    from testflow.proxy import verify_proxy_connection

    bad_cfg = ProxyConfig(host='nonexistent.invalid', port=8080)
    with pytest.raises(RuntimeError, match='Cannot resolve proxy host nonexistent.invalid'):
        verify_proxy_connection(bad_cfg, timeout=1.0)

    class Reject403Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(4096)
            self.request.sendall(b'HTTP/1.0 403 Forbidden\r\nX-Error-Code: 403\r\n\r\n')

    reject_srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), Reject403Handler)
    reject_srv.daemon_threads = True
    threading.Thread(target=reject_srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(RuntimeError, match='403 Forbidden'):
            verify_proxy_connection(ProxyConfig(host='127.0.0.1', port=reject_srv.server_address[1]), timeout=2.0)
    finally:
        reject_srv.shutdown()
        reject_srv.server_close()

    class OkHandler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(4096)
            self.request.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')

    srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), OkHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        good_cfg = ProxyConfig(
            host='127.0.0.1',
            port=srv.server_address[1],
            rotate_url='https://api.example/rotate',
            rotate_settle_seconds=0.0,
        )
        verify_proxy_connection(good_cfg, timeout=2.0)

        class JsonResp:
            status = 200
            def read(self, _=None):
                return b'{"status":"ok","new_ip":"9.9.9.9"}'
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        lookups = []
        bridge = LocalProxyBridge(
            good_cfg,
            rotate_opener=SimpleNamespace(open=lambda req, timeout=0: JsonResp()),
            ip_lookup=lambda _: lookups.append(1) or '8.8.8.8',
        )
        bridge._server = SimpleNamespace(server_address=('127.0.0.1', 55555))
        assert bridge.current_public_ip() == '8.8.8.8'
        label = bridge.rotate()
        assert 'IP: 9.9.9.9 (changed from 8.8.8.8)' in label
        assert len(lookups) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_close_existing_debug_chrome_targets_only_debug_profile(monkeypatch):
    import queue as queue_mod
    import threading as threading_mod
    from demo_launcher import DemoLauncher

    launcher = object.__new__(DemoLauncher)
    launcher.messages = queue_mod.Queue()
    calls = []
    open_states = iter([True, True, False])

    monkeypatch.setattr(DemoLauncher, '_port_open', staticmethod(lambda host, port, timeout=0.4: next(open_states)))
    monkeypatch.setattr('demo_launcher.subprocess.run', lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(returncode=0))
    monkeypatch.setattr('demo_launcher.time.sleep', lambda *_: None)

    cancel = threading_mod.Event()
    launcher._close_existing_debug_chrome('/Users/test/dvsa-chrome-debug', cancel)
    assert calls == [['/usr/bin/pkill', '-TERM', '-f', '--', '--user-data-dir=/Users/test/dvsa-chrome-debug']]
    kind, msg = launcher.messages.get_nowait()
    assert kind == 'line' and 'closing it automatically' in msg


def test_proxy_platform_compat_report_ip_and_list_rotate_response():
    from testflow.proxy import _parse_rotate_response, lookup_public_ip

    err, ip = _parse_rotate_response(b'[{"node_id": "gb-vod-1", "new_ip": "148.252.10.20"}]')
    assert err == '' and ip == '148.252.10.20'

    cfg = ProxyConfig(
        host='127.0.0.1',
        port=8888,
        password='internal',
        session_template='country-GB-session-{session}',
        rotate_url='http://127.0.0.1:8000/api/rotate?country=GB',
        report_ip=True,
    )
    bridge = LocalProxyBridge(cfg)
    assert bridge.ip_lookup is lookup_public_ip
    assert bridge.current_username() == 'country-GB-session-1'

    sim_err, _ = _parse_rotate_response(b'{"status": "ok", "new_ip": "148.252.10.20", "simulated": true}')
    assert 'SIMULATED' in sim_err

    class SimHeaderHandler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(4096)
            self.request.sendall(b'HTTP/1.1 200 Connection Established\r\nX-Proxy-Simulated: true\r\n\r\n')

    sim_srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), SimHeaderHandler)
    sim_srv.daemon_threads = True
    threading.Thread(target=sim_srv.serve_forever, daemon=True).start()
    try:
        from testflow.proxy import verify_proxy_connection
        with pytest.raises(RuntimeError, match='SIMULATED'):
            verify_proxy_connection(ProxyConfig(host='127.0.0.1', port=sim_srv.server_address[1]), timeout=2.0)
    finally:
        sim_srv.shutdown()
        sim_srv.server_close()


def test_workflow_prints_current_ip_across_proxy_and_search_logs(monkeypatch):
    cfg = ProxyConfig(host='127.0.0.1', port=8080, session_template='s-{session}', rotate_settle_seconds=0.0)
    ips = iter(['171.22.105.177', '188.29.10.22'])
    with LocalProxyBridge(cfg, ip_lookup=lambda _: next(ips)) as bridge:
        assert bridge.current_public_ip() == '171.22.105.177'
        rotator = ProxyRotator(control_url=bridge.control_url, control_token=bridge.control_token)
        assert rotator.current_ip() == '171.22.105.177'

        centres = load_centres(ROOT / 'input/Driving_Test_Centres.xlsx')
        candidate = load_candidates(ROOT / 'input/Driving_Test_Candidates.xlsx', centres, demo=True)[0]
        selectors = json.loads((ROOT / 'config/selectors.json').read_text())
        events = []
        fake_now = [100.0]
        monkeypatch.setattr('testflow.automation.time.monotonic', lambda: fake_now[0])
        wf = Workflow(
            SimpleNamespace(is_closed=lambda: False),
            candidate,
            centres,
            selectors,
            lambda s, m: events.append((s, m)),
            retry_on_no_match=True,
            wifi_switcher=rotator,
            wifi_switch_interval=15.0,
        )
        wf.current_ip = rotator.current_ip()
        wf.in_retry_loop = True
        wf.last_wifi_switch = 100.0
        fake_now[0] = 120.0
        assert wf.maybe_switch_wifi() is True
        assert 'from 171.22.105.177' in events[0][1]
        assert 'IP: 188.29.10.22' in events[1][1]
        assert 'Current IP: 188.29.10.22' in events[1][1]
        assert 'Current IP: 188.29.10.22' in wf._retry_stats_summary()


def test_return_to_centre_search_timeout_reports_session_expired():
    from testflow.automation import WorkflowStop

    class MissingLocator:
        def count(self):
            return 0

        def is_visible(self):
            return False

    class FakePage:
        url = 'https://driverpracticaltest.dvsa.gov.uk/application'

        def is_closed(self):
            return False

        def goto(self, *a, **kw):
            return None

    wf = Workflow.__new__(Workflow)
    wf.page = FakePage()
    wf.s = {'search_location': '#test-centres-input', 'search_submit': '#test-centres-submit', 'change_centre': '#change-test-centre'}
    wf.search_page_url = 'https://driverpracticaltest.dvsa.gov.uk/manage'
    wf.guard = lambda: ''
    wf.loc = lambda key: MissingLocator()
    wf.wait_visible = lambda loc, timeout=30000: (_ for _ in ()).throw(
        __import__('playwright.sync_api', fromlist=['TimeoutError']).TimeoutError('Timeout 399ms exceeded.')
    )

    with pytest.raises(WorkflowStop) as exc_info:
        wf.return_to_centre_search()
    assert exc_info.value.status == 'SESSION_EXPIRED'


def test_workflow_counts_unchanged_proxy_ip_as_rotate_failure(monkeypatch):
    cfg = ProxyConfig(host='127.0.0.1', port=8080, session_template='s-{session}', rotate_settle_seconds=0.0)
    with LocalProxyBridge(cfg, ip_lookup=lambda _: '193.164.20.223') as bridge:
        rotator = ProxyRotator(control_url=bridge.control_url, control_token=bridge.control_token)
        centres = load_centres(ROOT / 'input/Driving_Test_Centres.xlsx')
        candidate = load_candidates(ROOT / 'input/Driving_Test_Candidates.xlsx', centres, demo=True)[0]
        selectors = json.loads((ROOT / 'config/selectors.json').read_text())
        events = []
        fake_now = [100.0]
        monkeypatch.setattr('testflow.automation.time.monotonic', lambda: fake_now[0])
        wf = Workflow(
            SimpleNamespace(is_closed=lambda: False),
            candidate,
            centres,
            selectors,
            lambda s, m: events.append((s, m)),
            retry_on_no_match=True,
            wifi_switcher=rotator,
            wifi_switch_interval=15.0,
        )
        wf.current_ip = rotator.current_ip()
        wf.in_retry_loop = True
        wf.last_wifi_switch = 100.0
        wf.requests_on_current_ip = 9
        fake_now[0] = 120.0

        assert wf.maybe_switch_wifi() is False
        assert wf.switch_attempts == 1
        assert wf.switch_successes == 0
        assert wf.switch_failures == 1
        assert wf.same_ip_switches == 1
        assert wf.requests_on_current_ip == 9
        assert events[1][0] == 'PROXY_ROTATE_FAILED'
        assert 'SAME IP (193.164.20.223)' in events[1][1]
        assert 'Switches worked: 0/1' in events[1][1]









