from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request
from zipfile import ZipFile
import pytest

from testflow import cli
from testflow.models import InputError
from testflow.sources import export_url, download_sheet, SheetsRedirects, MAX_BYTES

LINK = 'https://docs.google.com/spreadsheets/d/example_ID-123/edit?usp=sharing#gid=123'


def test_export_is_whole_workbook_and_ignores_view_query():
    assert export_url(LINK) == 'https://docs.google.com/spreadsheets/d/example_ID-123/export?format=xlsx'


@pytest.mark.parametrize('url', [
    'http://docs.google.com/spreadsheets/d/id/edit',
    'https://docs.google.com.evil.test/spreadsheets/d/id/edit',
    'https://user:pass@docs.google.com/spreadsheets/d/id/edit',
    'https://docs.google.com:8443/spreadsheets/d/id/edit',
    'https://docs.google.com/spreadsheets/d/../edit',
    'https://drive.google.com/file/d/id/view', '', None, 123,
])
def test_reject_other_links(url):
    with pytest.raises(InputError):
        export_url(url)


class Response(BytesIO):
    def geturl(self):
        return 'https://doc-abc-sheets.googleusercontent.com/export/file'


class Opener:
    def __init__(self, raw=None, error=None):
        self.raw, self.error = raw, error

    def open(self, request, timeout):
        assert timeout == 30
        assert 'format=xlsx' in request.full_url
        if self.error:
            raise self.error
        return Response(self.raw)


def workbook_bytes():
    root = Path(__file__).resolve().parents[1]
    return (root / 'input' / 'Driving_Test_Centres.xlsx').read_bytes()


def test_download_preserves_valid_workbook(tmp_path):
    raw = workbook_bytes()
    result = download_sheet(LINK, tmp_path/'centres.xlsx', 'Centres', Opener(raw))
    assert result.read_bytes() == raw


@pytest.mark.parametrize('raw', [b'<html>sign in</html>', b'PK\x03\x04invalid', b'x'*(MAX_BYTES+1)])
def test_bad_responses_stop(tmp_path, raw):
    with pytest.raises(InputError):
        download_sheet(LINK, tmp_path/'bad.xlsx', 'Candidates', Opener(raw))


def test_zip_must_contain_an_excel_workbook(tmp_path):
    raw = BytesIO()
    with ZipFile(raw, 'w') as archive:
        archive.writestr('unrelated.txt', 'text')
    with pytest.raises(InputError, match='not a supported Excel'):
        download_sheet(LINK, tmp_path/'bad.xlsx', 'Candidates', Opener(raw.getvalue()))


@pytest.mark.parametrize('error', [URLError('secret response'), HTTPError(LINK,403,'secret',None,None), TimeoutError()])
def test_network_errors_are_clear_without_raw_data(tmp_path, error):
    with pytest.raises(InputError) as caught:
        download_sheet(LINK, tmp_path/'bad.xlsx', 'Candidates', Opener(error=error))
    assert 'secret' not in str(caught.value)


@pytest.mark.parametrize('url', ['https://accounts.google.com/login','http://docs.google.com/x','https://127.0.0.1/x','https://evil.test/x'])
def test_reject_redirects_to_login_or_other_hosts(url):
    with pytest.raises(InputError):
        SheetsRedirects().redirect_request(Request(export_url(LINK)),None,302,'Found',{},url)


def test_cli_google_validation_downloads_both_cleans_temp_and_never_launches_browser(monkeypatch,capsys,tmp_path):
    downloaded=[]
    root=Path(__file__).resolve().parents[1]
    def fake_download(url, destination, label):
        source=root/'input'/f'Driving_Test_{label}.xlsx'
        destination.write_bytes(source.read_bytes())
        downloaded.append(destination)
        return destination
    monkeypatch.setattr(cli,'download_sheet',fake_download)
    monkeypatch.setattr(cli,'sync_playwright',lambda: pytest.fail('validate-only launched browser'))
    assert cli.main(['--input-source','google','--validate-only','--demo','--data-dir',str(tmp_path/'data')]) == 0
    assert len(downloaded)==1
    assert all(not p.exists() for p in downloaded)
    assert 'Inputs valid (google)' in capsys.readouterr().out


def test_download_failure_never_falls_back_or_launches_browser(monkeypatch,tmp_path):
    def fail(*args):
        raise InputError('Candidates: download unavailable')
    monkeypatch.setattr(cli,'download_sheet',fail)
    monkeypatch.setattr(cli,'sync_playwright',lambda: pytest.fail('download failure launched browser'))
    assert cli.main(['--input-source','google','--validate-only','--demo','--data-dir',str(tmp_path/'data')]) == 2


def test_schema_failure_cleans_both_downloads_without_browser(monkeypatch,tmp_path):
    downloaded=[]
    def wrong_sheet(url,destination,label):
        # Real valid XLSX bytes, but a centre workbook cannot serve as Candidates.
        destination.write_bytes(workbook_bytes())
        downloaded.append(destination)
        return destination
    monkeypatch.setattr(cli,'download_sheet',wrong_sheet)
    monkeypatch.setattr(cli,'sync_playwright',lambda: pytest.fail('invalid schema launched browser'))
    assert cli.main(['--input-source','google','--validate-only','--demo','--data-dir',str(tmp_path/'data')]) == 2
    assert len(downloaded)==1
    assert all(not p.exists() for p in downloaded)
