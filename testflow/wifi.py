"""macOS Wi-Fi switching helper integrated with the driving-test workflow."""
import ipaddress
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener

NETWORKSETUP = '/usr/sbin/networksetup'
IPCONFIG = '/usr/sbin/ipconfig'
DEFAULT_WIFI_SHEET_URL = 'https://docs.google.com/spreadsheets/d/1_jH9XlTF8JYxOEuo6kM3-MQ9xS7iWeXpWZksOQhZ1C0/edit'


def networksetup(*args, secret=None, timeout=30):
    try:
        result = subprocess.run([NETWORKSETUP, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError('networksetup timed out; check the Wi-Fi menu.') from None
    output = (result.stdout + result.stderr).strip()
    if secret:
        output = output.replace(secret, '[redacted]')
    if result.returncode or re.search(r'AuthorizationCreate\(\) failed|failed to join|could not (?:join|find)|error:', output, re.I):
        raise RuntimeError(output or f'networksetup failed (exit {result.returncode})')
    return output


def wifi_device():
    ports = networksetup('-listallhardwareports')
    match = re.search(r'Hardware Port: (?:Wi-Fi|AirPort)\s*\nDevice: (\S+)', ports, re.I)
    if not match:
        raise RuntimeError('Could not find a Wi-Fi interface. Check Wi-Fi is available in macOS System Settings.')
    return match.group(1)


def current_wifi_network(device=None):
    device = device or wifi_device()
    output = networksetup('-getairportnetwork', device)
    prefix = 'Current Wi-Fi Network: '
    if not output.startswith(prefix):
        return ''
    name = output[len(prefix):].strip()
    if name.casefold() in ('', '<redacted>', 'none'):
        return ''
    return name


def preferred_wifi_networks(device=None):
    device = device or wifi_device()
    output = networksetup('-listpreferredwirelessnetworks', device)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines or re.match(r'^There are no preferred networks\b', lines[0], re.I):
        return []
    if re.match(r'^Preferred networks on\b', lines[0], re.I):
        lines = lines[1:]
    return [line for line in lines if line and line.casefold() != '<redacted>']


def match_system_networks(sheet_networks, device=None):
    """Filter sheet networks to those present in this Mac's saved Wi-Fi list."""
    try:
        system_networks = preferred_wifi_networks(device)
    except RuntimeError:
        return list(sheet_networks), False
    if not system_networks:
        return list(sheet_networks), False
    system_set = set(system_networks)
    matched = [(name, password) for name, password in sheet_networks if name in system_set]
    if len(matched) >= 2:
        return matched, True
    return list(sheet_networks), False


def wait_for_ipv4(device, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = subprocess.run([IPCONFIG, 'getifaddr', device], capture_output=True, text=True, timeout=5)
            address = result.stdout.strip()
            if result.returncode == 0 and address:
                parsed = ipaddress.IPv4Address(address)
                if not (parsed.is_link_local or parsed.is_loopback or parsed.is_unspecified):
                    return address
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        time.sleep(0.25)
    return ''


def parse_network_records(headers, rows):
    headers = [str(value or '').strip().casefold() for value in headers]
    if len([h for h in headers if h]) != len(set(h for h in headers if h)):
        raise RuntimeError('Duplicate network column headers.')
    if 'network name (ssid)' not in headers:
        raise RuntimeError('Networks must have a Network name (SSID) column.')
    networks, seen = [], set()
    for number, values in rows:
        record = dict(zip(headers, list(values) + [''] * max(0, len(headers) - len(values))))
        name = str(record.get('network name (ssid)') or '').strip()
        if not name:
            continue
        if any(isinstance(v, str) and v.startswith('=') for v in values):
            raise RuntimeError(f'Networks row {number}: formulas are not supported.')
        if name.startswith('-') or name in seen:
            raise RuntimeError(f'Networks row {number}: invalid or duplicate network name.')
        seen.add(name)
        if str(record.get('username') or '').strip():
            raise RuntimeError(f'Networks row {number}: username-based enterprise Wi-Fi is not supported.')
        password = str(record.get('password') or '')
        networks.append((name, password))
    if not networks:
        raise RuntimeError('No Wi-Fi networks are listed.')
    return networks


def pick_from_records(headers, rows, current, chooser=secrets.choice):
    networks = parse_network_records(headers, rows)
    candidates = [(name, password) for name, password in networks if name != current]
    if not candidates:
        raise RuntimeError('No different network is listed; the connection was not changed.')
    return chooser(candidates)


def load_sheet_networks(path):
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise RuntimeError('Excel support requires openpyxl. Install it in your Python environment.') from None
    path = Path(path)
    if not path.is_file() or path.suffix.lower() != '.xlsx':
        raise RuntimeError('Provide a local .xlsx workbook.')
    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        if 'Wi-Fi Networks' not in workbook.sheetnames:
            raise RuntimeError('Workbook must contain a Wi-Fi Networks sheet.')
        rows = workbook['Wi-Fi Networks'].iter_rows(max_col=30, max_row=1001)
        headers = [cell.value for cell in next(rows)]
        records = ((number, [cell.value for cell in cells]) for number, cells in enumerate(rows, 2))
        return parse_network_records(headers, records)
    finally:
        workbook.close()


def load_google_networks(url, credentials_path):
    parsed = urlparse(url)
    match = re.fullmatch(r'/spreadsheets/d/([a-zA-Z0-9_-]+)(?:/(?:edit|view|export))?/?', parsed.path)
    if parsed.scheme != 'https' or parsed.hostname != 'docs.google.com' or parsed.port not in (None, 443) or not match:
        raise RuntimeError('Provide a valid Google Sheets URL.')
    try:
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import AuthorizedSession
        creds = Credentials.from_service_account_file(
            str(credentials_path),
            scopes=['https://www.googleapis.com/auth/spreadsheets.readonly'],
        )
        response = AuthorizedSession(creds).get(
            'https://sheets.googleapis.com/v4/spreadsheets/' + match.group(1) + '/values/Networks%21A1%3AAD1001',
            params={'valueRenderOption': 'FORMULA'},
            timeout=30,
        )
        if not response.ok:
            raise RuntimeError(f'Google Sheets returned HTTP {response.status_code}; check access to the Networks tab.')
        values = response.json().get('values', [])
        if not values:
            raise RuntimeError('Networks tab is empty.')
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError('Could not read Networks; check Google credentials, access and network connection.') from None
    return parse_network_records(values[0], enumerate(values[1:], 2))


class WifiSwitcher:
    """Rotates among saved Wi-Fi networks on macOS without logging credentials."""

    def __init__(self, networks, current_network='', chooser=secrets.choice, device=None, ipv4_timeout=15.0, report_ip=False):
        if len(networks) < 2:
            raise RuntimeError('At least two Wi-Fi networks are required to switch networks automatically.')
        self.networks = list(networks)
        self.current_network = (current_network or '').strip()
        self.chooser = chooser
        self.device = device
        self.ipv4_timeout = ipv4_timeout
        self.report_ip = report_ip
        self.last_ip = ''

    def current_ip(self):
        return self.last_ip

    def _ordered_candidates(self, current):
        candidates = [(name, password) for name, password in self.networks if name != current]
        if not candidates:
            raise RuntimeError('No different network is listed; the connection was not changed.')
        remaining = list(candidates)
        ordered = []
        while remaining:
            picked = self.chooser(remaining)
            ordered.append(picked)
            remaining.remove(picked)
        return ordered

    def switch(self):
        if sys.platform != 'darwin':
            raise RuntimeError('Automatic Wi-Fi switching requires macOS.')
        device = self.device or wifi_device()
        detected = current_wifi_network(device)
        if detected and self.current_network and detected != self.current_network:
            # Prefer macOS's actual reported SSID when available.
            self.current_network = detected
        current = detected or self.current_network
        candidates = self._ordered_candidates(current)
        last_error = None
        for target, password in candidates:
            if not target.strip() or target.startswith('-'):
                continue
            try:
                if password:
                    networksetup('-setairportnetwork', device, target, password, secret=password)
                else:
                    networksetup('-setairportnetwork', device, target)
                after = current_wifi_network(device)
                if after and after != target:
                    raise RuntimeError(f'macOS reported {after} instead of {target}.')
                if self.ipv4_timeout > 0:
                    wait_for_ipv4(device, timeout=self.ipv4_timeout)
                self.current_network = target
                if self.report_ip:
                    ip = self._lookup_public_ip()
                    if ip:
                        self.last_ip = ip
                        return f'{target} (IP: {ip})'
                return target
            except RuntimeError as error:
                last_error = error
        detail = str(last_error) if last_error else 'No candidate Wi-Fi network succeeded.'
        if '-3924' in detail:
            detail += ' macOS rejected the join request; check saved credentials in the Wi-Fi menu.'
        raise RuntimeError(f'Wi-Fi switch failed: {detail}')

    @staticmethod
    def _lookup_public_ip():
        try:
            opener = build_opener(ProxyHandler({}))
            with opener.open('https://api.ipify.org', timeout=4.0) as response:
                ip = response.read(64).decode('utf-8', errors='ignore').strip()
                return ip if ip and len(ip) <= 45 and ' ' not in ip else ''
        except Exception:
            return ''
