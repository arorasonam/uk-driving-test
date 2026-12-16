"""Authenticated Sheets access. Never log credentials, tokens or raw responses."""
from datetime import datetime, timedelta
import time
from urllib.parse import quote

from .models import InputError
from .sources import export_url

TRANSIENT_STATUS_CODES = {500, 502, 503, 504}
DEFAULT_RETRY_DELAYS = (1.0, 2.0, 3.0, 4.0)


class Sheets:
    def __init__(self, credentials_path, session=None, retry_delays=DEFAULT_RETRY_DELAYS):
        self.retry_delays = tuple(retry_delays)
        self._credentials = None
        self._session_cls = None
        if session is not None:
            self.session = session
            return
        try:
            from google.oauth2.service_account import Credentials
            from google.auth.transport.requests import AuthorizedSession
        except ImportError:
            raise InputError('Install the updated requirements.txt to enable authenticated Google Sheets access') from None
        try:
            self._credentials = Credentials.from_service_account_file(str(credentials_path),
                scopes=['https://www.googleapis.com/auth/spreadsheets'])
            self._session_cls = AuthorizedSession
            self.session = AuthorizedSession(self._credentials)
        except Exception:
            raise InputError('Cannot load service-account credentials; check --google-credentials') from None

    def _reset_session(self):
        close = getattr(self.session, 'close', None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
        if self._session_cls is not None and self._credentials is not None:
            self.session = self._session_cls(self._credentials)

    def request(self, method, path, **kwargs):
        url = 'https://sheets.googleapis.com/v4/spreadsheets/' + path
        delays = self.retry_delays
        for attempt in range(len(delays) + 1):
            try:
                response = self.session.request(method, url, timeout=30, **kwargs)
                if not 200 <= response.status_code < 300:
                    if response.status_code in TRANSIENT_STATUS_CODES and attempt < len(delays):
                        self._reset_session()
                        time.sleep(delays[attempt])
                        continue
                    # The API error message is actionable (permissions, API disabled, bad range), not a dump of request data.
                    body = response.json().get('error', {})
                    reason = str(body.get('message', 'Request rejected'))[:700]
                    raise InputError(f'Google Sheets HTTP {response.status_code}: {reason}')
                return response.json()
            except InputError:
                raise
            except Exception:
                if attempt < len(delays):
                    self._reset_session()
                    time.sleep(delays[attempt])
                    continue
                raise InputError('Google Sheets request failed; check network access and service-account authentication') from None

    def table(self, url, preferred, required):
        spreadsheet_id = export_url(url).split('/d/')[1].split('/')[0]
        metadata = self.request('GET', spreadsheet_id, params={'fields':'sheets.properties'})
        sheets = [s['properties'] for s in metadata.get('sheets', [])]
        chosen = next((s for s in sheets if s['title'] == preferred), None)
        if chosen is None and len(sheets) == 1:
            chosen = sheets[0]
        if chosen is None:
            raise InputError(f'Cannot identify {preferred} worksheet; use that tab name or a single-tab workbook')
        table = SheetTable(self, spreadsheet_id, chosen['title'], chosen['sheetId'], chosen['gridProperties']['columnCount'])
        headers, _ = table.read()
        if not required <= set(headers):
            raise InputError(f'{preferred}: missing headers: {", ".join(sorted(required-set(headers)))}')
        return table


class SheetTable:
    def __init__(self, client, spreadsheet_id, title, sheet_id, columns):
        self.client, self.spreadsheet_id, self.title = client, spreadsheet_id, title
        self.sheet_id, self.columns = sheet_id, columns

    def read(self):
        area = "'" + self.title.replace("'", "''") + "'!A1:BH1002"
        result = self.client.request('GET', self.spreadsheet_id + '/values/' + quote(area, safe=''),
                                    params={'valueRenderOption':'FORMULA', 'dateTimeRenderOption':'SERIAL_NUMBER'})
        values = result.get('values', [])
        if not values:
            raise InputError('Google worksheet is empty')
        headers = [str(v).strip() for v in values[0]]
        while headers and not headers[-1]:
            headers.pop()
        if len(headers)>60 or len(headers)!=len(set(headers)) or '' in headers:
            raise InputError('Google worksheet has blank/duplicate headers or more than 60 columns')
        records = []
        for number, cells in enumerate(values[1:], 2):
            if not any(v not in ('', None) for v in cells):
                continue
            if number>1001 or any(v not in ('',None) for v in cells[len(headers):]):
                raise InputError('Google worksheet exceeds 1000 records or has values outside its headers')
            records.append((number,dict(zip(headers,cells+['']*(len(headers)-len(cells))))))
        return headers, records

    def write_cells(self, cells):
        # Update only explicitly addressed metadata cells, never candidate form values.
        if cells:
            highest = max(column for _,column,_ in cells)
            if highest>self.columns:
                self.client.request('POST', self.spreadsheet_id+':batchUpdate', json={'requests':[{
                    'appendDimension':{'sheetId':self.sheet_id,'dimension':'COLUMNS','length':highest-self.columns}}]})
                self.columns=highest
            data=[]
            for row,column,value in cells:
                name=''
                while column:
                    column,index=divmod(column-1,26)
                    name=chr(65+index)+name
                area="'"+self.title.replace("'","''")+"'!"+name+str(row)
                data.append({'range':area,'values':[[value]]})
            self.client.request('POST',self.spreadsheet_id+'/values:batchUpdate',json={'valueInputOption':'RAW','data':data})


def google_dates(row):
    row=dict(row)
    for name in ('date_from','date_to'):
        value=row.get(name)
        if isinstance(value,(int,float)) and not isinstance(value,bool):
            try:
                row[name]=(datetime(1899,12,30)+timedelta(days=value)).date()
            except (ValueError,OverflowError):
                raise InputError(f'Invalid Excel date in {name}') from None
        elif isinstance(value,str):
            try:
                row[name]=datetime.strptime(value.strip(),'%d/%m/%Y').date()
            except ValueError:
                pass  # The normal model validator accepts ISO dates and reports invalid ones.
    return row
