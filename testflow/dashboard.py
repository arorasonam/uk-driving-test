"""Local, operator-led preparation dashboard.

This module intentionally does not start a browser automation session or make
requests to DVSA.  It only reads the configured candidate source, lets the
operator manage the local queue, and provides a normal link to GOV.UK.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit
import webbrowser

from .excel import load_centres
from .models import InputError
from .queue import LocalTable, QueueItem, StatusQueue, centre_records, status_of
from .sheets import Sheets

STATIC_ROOT = Path(__file__).resolve().parent.parent / 'dashboard'
OFFICIAL_BOOKING_URL = 'https://www.gov.uk/book-driving-test'


@dataclass(frozen=True)
class DashboardOptions:
    input_source: str
    candidates: Path
    centres: Path
    sheets_config: Path
    google_credentials: Path
    centres_url: str | None = None
    candidates_url: str | None = None


class DashboardService:
    def __init__(self, options: DashboardOptions):
        self.options = options

    def _resources(self):
        if self.options.input_source == 'local':
            return StatusQueue(LocalTable(self.options.candidates)), load_centres(self.options.centres)
        try:
            config = json.loads(self.options.sheets_config.read_text(encoding='utf-8'))
            if not isinstance(config, dict):
                raise ValueError
        except (OSError, ValueError):
            raise InputError('Cannot read Google Sheets configuration; check --sheets-config JSON') from None
        client = Sheets(self.options.google_credentials)
        candidate_table = client.table(
            self.options.candidates_url or config.get('candidates_url', ''), 'Candidates', {'licence_number'}
        )
        centres = load_centres(self.options.centres)
        return StatusQueue(candidate_table), centres

    @staticmethod
    def _prepared(queue: StatusQueue) -> bool:
        headers, _ = queue.table.read()
        lowered = {header.casefold() for header in headers}
        return {'status', 'error'}.issubset(lowered)

    @staticmethod
    def _item(queue: StatusQueue, row_number: int) -> QueueItem:
        _, records = queue.table.read()
        for number, row in records:
            if number == row_number:
                return QueueItem(number, row)
        raise InputError(f'Candidates row {row_number}: row was not found; refresh the dashboard')

    @staticmethod
    def _candidate_payload(item: QueueItem, candidate, centres: dict) -> dict[str, Any]:
        selected_centres = [
            {'id': centre_id, 'name': centres[centre_id].centre_name}
            for centre_id in candidate.centre_ids if centre_id in centres
        ]
        return {
            'row': item.number,
            'status': status_of(item.raw),
            'error': str(next((v for k, v in item.raw.items() if k.casefold() == 'error'), '') or ''),
            'candidate': {
                'candidate_id': candidate.candidate_id,
                'licence_number': candidate.licence_number.get_secret_value(),
                'name': f'{candidate.title} {candidate.first_names} {candidate.surname}',
                'test_type': candidate.test_type,
                'address': ', '.join(part for part in [candidate.address_line_1, candidate.address_line_2, candidate.address_line_3, candidate.town, candidate.county, candidate.postcode] if part),
                'email': candidate.email,
                'phone_number': candidate.phone_number,
                'search_location': candidate.search_location,
                'date_from': candidate.date_from.isoformat(),
                'date_to': candidate.date_to.isoformat(),
                'any_available_date': candidate.any_available_date,
                'time_from': candidate.time_from.strftime('%H:%M'),
                'time_to': candidate.time_to.strftime('%H:%M'),
                'allowed_weekdays': candidate.allowed_weekdays,
                'approved_centres': selected_centres,
            },
        }

    def snapshot(self) -> dict[str, Any]:
        queue, centres = self._resources()
        headers, records = queue.table.read()
        counts = Counter(status_of(row) for _, row in records)
        response: dict[str, Any] = {
            'input_source': self.options.input_source,
            'prepared': self._prepared(queue),
            'counts': {state: counts.get(state, 0) for state in ('Pending', 'In Progress', 'Completed', 'Failed')},
            'official_booking_url': OFFICIAL_BOOKING_URL,
            'next': None,
        }
        pending = queue.pending()
        if pending:
            item = pending[0]
            try:
                response['next'] = self._candidate_payload(item, item.candidate(centres), centres)
            except InputError as error:
                response['next'] = {'row': item.number, 'status': status_of(item.raw), 'validation_error': str(error)}
        return response

    def prepare(self) -> dict[str, Any]:
        queue, _ = self._resources()
        queue.prepare()
        return self.snapshot()

    def claim(self, row_number: int) -> dict[str, Any]:
        queue, centres = self._resources()
        item = self._item(queue, row_number)
        item.candidate(centres)  # Do not claim a malformed candidate row.
        queue.claim(item)
        return self.snapshot()

    def complete(self, row_number: int) -> dict[str, Any]:
        queue, _ = self._resources()
        queue.update(self._item(queue, row_number), 'Completed', '', expected='In Progress')
        return self.snapshot()

    def fail(self, row_number: int, error: str) -> dict[str, Any]:
        cleaned = re.sub(r'[\r\n\t]+', ' ', str(error)).strip()
        if not cleaned:
            raise InputError('Enter a short reason before marking the row as Failed')
        queue, _ = self._resources()
        queue.update(self._item(queue, row_number), 'Failed', cleaned[:4000], expected='In Progress')
        return self.snapshot()

    def reset(self, row_number: int) -> dict[str, Any]:
        queue, _ = self._resources()
        queue.update(self._item(queue, row_number), 'Pending', '', expected='Failed', clear_selection=True)
        return self.snapshot()


def _json(handler: BaseHTTPRequestHandler, status: int, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    handler.send_response(status)
    handler.send_header('Content-Type', 'application/json; charset=utf-8')
    handler.send_header('Content-Length', str(len(data)))
    _headers(handler)
    handler.end_headers()
    handler.wfile.write(data)


def _headers(handler: BaseHTTPRequestHandler) -> None:
    handler.send_header('Cache-Control', 'no-store')
    handler.send_header('X-Content-Type-Options', 'nosniff')
    handler.send_header('Referrer-Policy', 'no-referrer')
    handler.send_header('Content-Security-Policy', "default-src 'self'; connect-src 'self'; style-src 'self'; script-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")


def make_handler(service: DashboardService):
    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = 'BookingPreparationDashboard/1.0'

        def log_message(self, _format, *_args):
            return  # Candidate data must not be written to terminal logs.

        def do_GET(self):
            path = urlsplit(self.path).path
            try:
                if path == '/api/summary':
                    return _json(self, HTTPStatus.OK, service.snapshot())
                if path == '/':
                    path = '/index.html'
                assets = {'/index.html': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css'}
                filename = assets.get(path)
                if filename is None:
                    return _json(self, HTTPStatus.NOT_FOUND, {'error': 'Not found'})
                content = (STATIC_ROOT / filename).read_bytes()
                content_type = {'index.html': 'text/html; charset=utf-8', 'app.js': 'application/javascript; charset=utf-8', 'style.css': 'text/css; charset=utf-8'}[filename]
                self.send_response(HTTPStatus.OK)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(content)))
                _headers(self)
                self.end_headers()
                self.wfile.write(content)
            except InputError as error:
                _json(self, HTTPStatus.BAD_REQUEST, {'error': str(error)})
            except OSError:
                _json(self, HTTPStatus.SERVICE_UNAVAILABLE, {'error': 'The configured workbook or sheet cannot be accessed.'})

        def do_POST(self):
            path = urlsplit(self.path).path
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if length > 8192:
                    raise InputError('Request is too large')
                body = json.loads(self.rfile.read(length) or b'{}')
                if not isinstance(body, dict):
                    raise InputError('Request must be an object')
                row = int(body.get('row', 0))
                if row < 2:
                    raise InputError('Invalid candidate row')
                action = {'/api/claim': service.claim, '/api/complete': service.complete, '/api/reset': service.reset}.get(path)
                if action:
                    return _json(self, HTTPStatus.OK, action(row))
                if path == '/api/fail':
                    return _json(self, HTTPStatus.OK, service.fail(row, body.get('error', '')))
                if path == '/api/prepare':
                    return _json(self, HTTPStatus.OK, service.prepare())
                return _json(self, HTTPStatus.NOT_FOUND, {'error': 'Not found'})
            except (ValueError, TypeError, InputError) as error:
                _json(self, HTTPStatus.BAD_REQUEST, {'error': str(error)})
            except OSError:
                _json(self, HTTPStatus.SERVICE_UNAVAILABLE, {'error': 'The configured workbook or sheet cannot be accessed.'})

    return DashboardHandler


@contextmanager
def serve_dashboard(options: DashboardOptions, port: int = 8001):
    server = ThreadingHTTPServer(('127.0.0.1', port), make_handler(DashboardService(options)))
    try:
        host, assigned_port = server.server_address[:2]
        yield server, f'http://{host}:{assigned_port}/'
    finally:
        server.server_close()


def run_dashboard(options: DashboardOptions, port: int = 8001, open_browser: bool = False) -> None:
    with serve_dashboard(options, port) as (server, url):
        print('Preparation dashboard:', url, flush=True)
        print('This dashboard does not automate GOV.UK or submit payments.', flush=True)
        if open_browser:
            webbrowser.open(url, new=1)
        server.serve_forever()
