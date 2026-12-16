"""Download a bounded, anonymous Google Sheets XLSX snapshot for one run."""
from pathlib import Path
import re
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

from .models import InputError

MAX_BYTES = 5 * 1024 * 1024


def export_url(shared_url):
    if not isinstance(shared_url, str):
        raise InputError('Google Sheets input requires an HTTPS docs.google.com spreadsheet link')
    try:
        parsed = urlsplit(shared_url)
        valid = (parsed.scheme == 'https' and parsed.hostname == 'docs.google.com'
                 and parsed.port in (None, 443) and not parsed.username and not parsed.password)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise InputError('Google Sheets input requires an HTTPS docs.google.com spreadsheet link')
    match = re.fullmatch(r'/spreadsheets/d/([A-Za-z0-9_-]+)(?:/(?:edit|view|export))?/?', parsed.path)
    if not match:
        raise InputError('Use a Google Sheets /spreadsheets/d/ID/edit sharing link')
    return f'https://docs.google.com/spreadsheets/d/{match[1]}/export?format=xlsx'


def allowed_download_url(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        return (parsed.scheme == 'https' and parsed.port in (None, 443)
                and not parsed.username and not parsed.password
                and (host == 'docs.google.com' or host.endswith('.googleusercontent.com')))
    except (ValueError, TypeError):
        return False


class SheetsRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        if not allowed_download_url(new_url):
            raise InputError('Google Sheets download redirected to a login or unsupported host; check public download access')
        return super().redirect_request(request, fp, code, message, headers, new_url)


def download_sheet(shared_url, destination, label, opener=None):
    url = export_url(shared_url)
    opener = opener or build_opener(SheetsRedirects())
    try:
        request = Request(url, headers={'User-Agent': 'ExcelDrivingTestFlow/1.0', 'Cache-Control': 'no-cache'})
        with opener.open(request, timeout=30) as response:
            if not allowed_download_url(response.geturl()):
                raise InputError(f'{label}: download requires public access without Google sign-in')
            raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise InputError(f'{label}: download exceeds 5 MB')
        if not raw.startswith(b'PK\x03\x04'):
            raise InputError(f'{label}: Google returned a web page instead of Excel; check sharing and download permissions')
        destination = Path(destination)
        destination.write_bytes(raw)
        try:
            with ZipFile(destination) as archive:
                if (sum(item.file_size for item in archive.infolist()) > 30 * 1024 * 1024
                        or not {'[Content_Types].xml', 'xl/workbook.xml'} <= set(archive.namelist())):
                    raise InputError(f'{label}: response is not a supported Excel workbook (30 MB expanded limit)')
        except BadZipFile:
            raise InputError(f'{label}: invalid Excel download') from None
        return destination
    except HTTPError as error:
        raise InputError(f'{label}: Google download failed (HTTP {error.code}); check public sharing/download permissions or try later') from None
    except (URLError, TimeoutError, socket.timeout):
        raise InputError(f'{label}: could not download Google Sheet; check network access and try again') from None
