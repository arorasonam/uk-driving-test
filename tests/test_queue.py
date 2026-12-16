from copy import deepcopy
from datetime import date
from pathlib import Path
import json
import shutil
import pytest

from testflow.excel import load_centres, load_candidates
from testflow.models import InputError
from testflow.queue import StatusQueue, LocalTable, run_queue, safe_error, centre_records
from testflow.sheets import Sheets, SheetTable, google_dates
from testflow.store import Store

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture
def registry():
    return load_centres(ROOT/'input/Driving_Test_Centres.xlsx')


@pytest.fixture
def profile(registry):
    candidate=load_candidates(ROOT/'input/Driving_Test_Candidates.xlsx',registry,demo=True)[0]
    row=candidate.model_dump()
    row['licence_number']=candidate.licence_number.get_secret_value()
    row.pop('candidate_id')
    row.pop('enabled')
    row['centers']='Brentwood'
    return row


class Table:
    def __init__(self,records,headers=None):
        self.headers=list(headers or dict.fromkeys(k for row in records for k in row))
        self.records=[deepcopy(row) for row in records]
        self.writes=[]

    def read(self):
        return list(self.headers),[(n,{h:r.get(h,'') for h in self.headers}) for n,r in enumerate(self.records,2)]

    def write_cells(self,cells):
        self.writes.extend(cells)
        for row,col,value in cells:
            if row==1:
                while len(self.headers)<col:
                    self.headers.append('')
                self.headers[col-1]=value
            else:
                self.records[row-2][self.headers[col-1]]=value


def queue_for(*records):
    table=Table(records)
    queue=StatusQueue(table)
    queue.prepare()
    return queue,table


def test_pending_default_and_sequence_skip_other_statuses(profile):
    states=['Completed','','In Progress','Pending','Failed']
    queue,table=queue_for(*[{**profile,'licence_number':f'DEMO-LICENCE-{i}','Status':s} for i,s in enumerate(states)])
    assert [item.number for item in queue.pending()]==[3,5]
    assert table.records[1]['Status']=='Pending'
    assert 'Error' in table.headers


def test_candidate_id_and_enabled_are_not_required(profile,registry):
    queue,_=queue_for(profile)
    candidate=queue.pending()[0].candidate(registry)
    assert candidate.candidate_id=='ROW-2'
    assert candidate.enabled is True


def test_postcode_row_can_omit_preferred_centre_without_unknown_key_error(profile,registry):
    profile.pop('preferred_centre_id')
    profile.update(search_location='SS14',time_from='',time_to='',selection_policy='')
    queue,_=queue_for(profile)
    candidate=queue.pending()[0].candidate(registry)
    assert candidate.search_location=='SS14'
    assert candidate.centre_ids==['gb-brentwood-london']


def test_attach_limit_leaves_later_pending_rows_untouched(profile,registry,tmp_path):
    queue,table=queue_for(profile,{**profile,'licence_number':'DEMO-LICENCE-02'})
    calls=[]
    with_store=Store(tmp_path/'data')
    try:
        results=run_queue(queue,registry,lambda candidate,run_id: (
            calls.append(candidate.candidate_id) or {'status':'PAYMENT_HANDOVER'}),with_store,limit=1)
    finally:
        with_store.close()
    assert len(results)==len(calls)==1
    assert table.records[0]['Status']=='In Progress'
    assert table.records[1]['Status']=='Pending'


def test_form_success_stays_in_progress_until_telegram(profile,registry,tmp_path):
    queue,table=queue_for(profile)
    with_store=Store(tmp_path)
    try:
        def runner(candidate,run_id):
            assert table.records[0]['Status']=='In Progress'
            assert table.records[0]['Error']==''
            return {'status':'CANDIDATE_DETAILS_COMPLETE'}
        result=run_queue(queue,registry,runner,with_store)[0]
        assert result['notification_pending'] is True
        assert table.records[0]['Status']=='In Progress'
        assert table.records[0]['Error']==''
        assert queue.pending()==[]
    finally:
        with_store.close()


@pytest.mark.parametrize('notified',[True,False])
def test_only_confirmed_notification_completes(profile,registry,tmp_path,notified):
    queue,table=queue_for(profile)
    store=Store(tmp_path)
    try:
        run_queue(queue,registry,lambda c,r:{'status':'PAYMENT_HANDOVER'},store,notify=lambda c,r:notified)
        assert table.records[0]['Status']==('Completed' if notified else 'Failed')
        assert bool(table.records[0]['Error']) is (not notified)
    finally:
        store.close()


@pytest.mark.parametrize('stamp,expected_date,expected_time',[
    ('2027-04-27T08:20:00+00:00','2027-04-27','09:20'),
    ('2027-01-15T08:20:00+00:00','2027-01-15','08:20')])
def test_selected_appointment_written_in_uk_time_without_completing_booking(profile,registry,tmp_path,stamp,expected_date,expected_time):
    queue,table=queue_for(profile)
    store=Store(tmp_path)
    try:
        result=run_queue(queue,registry,lambda c,r:{'status':'PAYMENT_HANDOVER',
            'selection':{'centre_name':'Brentwood (London)','starts_at_uk':stamp}},store)[0]
        assert result['selection_written'] is True
        assert table.records[0]['selected_centre']=='Brentwood (London)'
        assert table.records[0]['selected_date']==expected_date
        assert table.records[0]['selected_time_uk']==expected_time
        assert table.records[0]['Status']=='In Progress'
        assert queue.pending()==[]
    finally:
        store.close()


def test_claim_clears_previous_selection_and_metadata_does_not_change_inputs(profile,registry):
    queue,table=queue_for({**profile,'selected_centre':'Old centre','selected_date':'2027-01-01','selected_time_uk':'08:00'})
    item=queue.pending()[0]
    item.candidate(registry)
    queue.claim(item)
    assert all(table.records[0][key]=='' for key in ('selected_centre','selected_date','selected_time_uk'))
    queue.record_selection(item,{'centre_name':'Tilbury','starts_at_uk':'2027-04-26T09:00:00+01:00'})
    queue.update(item,'Completed')
    assert table.records[0]['Status']=='Completed'


def test_payment_callback_completes_before_runner_returns_and_sends_only_once(profile,registry,tmp_path):
    queue,table=queue_for(profile)
    store=Store(tmp_path)
    calls=[]
    def notify(candidate,result):
        calls.append(candidate.candidate_id)
        assert table.records[0]['selected_date']=='2027-04-27'
        assert table.records[0]['Status']=='In Progress'
        return True
    def runner(candidate,run_id,handover):
        result={'status':'PAYMENT_HANDOVER','selection':{'centre_name':'Tilbury','starts_at_uk':'2027-04-27T09:00:00+01:00'}}
        handover(result)
        assert table.records[0]['Status']=='Completed'
        handover(result)
        return result
    try:
        result=run_queue(queue,registry,runner,store,notify=notify,runner_accepts_handover=True)[0]
        assert calls==['ROW-2']
        assert result['notification_sent'] is True
    finally:
        store.close()


def test_candidate_stop_keeps_in_progress_without_payment_notification(profile,registry,tmp_path):
    queue,table=queue_for(profile)
    store=Store(tmp_path)
    calls=[]
    try:
        result=run_queue(queue,registry,lambda c,r:{'status':'CANDIDATE_DETAILS_COMPLETE'},store,
                         notify=lambda c,r:calls.append(c.candidate_id) or True)[0]
        assert calls==[]
        assert result['notification_pending'] is True
        assert table.records[0]['Status']=='In Progress'
    finally:
        store.close()


def test_actual_failure_message_written_and_next_row_processed(profile,registry,tmp_path):
    queue,table=queue_for(profile,{**profile,'licence_number':'DEMO-LICENCE-02'})
    store=Store(tmp_path)
    calls=[]
    try:
        def runner(candidate,run_id):
            calls.append(candidate.candidate_id)
            return {'status':'NO_MATCH','error':'No appointment satisfies the selected centre/date/time.'}
        run_queue(queue,registry,runner,store)
        assert calls==['ROW-2','ROW-3']
        assert all(r['Status']=='Failed' for r in table.records)
        assert table.records[0]['Error']=='No appointment satisfies the selected centre/date/time.'
    finally:
        store.close()


def test_invalid_row_records_field_error_then_continues(profile,registry,tmp_path):
    queue,table=queue_for({**profile,'email':'invalid'},{**profile,'licence_number':'DEMO-LICENCE-02'})
    store=Store(tmp_path)
    calls=[]
    try:
        run_queue(queue,registry,lambda c,r:calls.append(c.candidate_id) or {'status':'CANDIDATE_DETAILS_COMPLETE'},store)
        assert table.records[0]['Status']=='Failed'
        assert 'email' in table.records[0]['Error']
        assert calls==['ROW-3']
    finally:
        store.close()


def test_moved_row_uses_licence_not_stale_row_number(profile):
    queue,table=queue_for(profile,{**profile,'licence_number':'DEMO-LICENCE-02'})
    item=queue.pending()[0]
    table.records.reverse()
    queue.claim(item)
    assert table.records[1]['Status']=='In Progress'
    assert table.records[0]['Status']=='Pending'


def test_edited_profile_or_changed_status_is_not_overwritten(profile):
    queue,table=queue_for(profile)
    item=queue.pending()[0]
    table.records[0]['Status']='Completed'
    with pytest.raises(InputError,match='status changed'):
        queue.claim(item)
    table.records[0]['Status']='Pending'
    table.records[0]['email']='changed@example.com'
    with pytest.raises(InputError,match='inputs changed'):
        queue.claim(item)


def test_local_workbook_statuses_survive_reload_without_profile_changes(tmp_path):
    path=tmp_path/'candidates.xlsx'
    shutil.copy2(ROOT/'input/Driving_Test_Candidates.xlsx',path)
    queue=StatusQueue(LocalTable(path))
    old=queue.pending()[0].raw
    queue.prepare()
    item=queue.pending()[0]
    queue.claim(item)
    queue.update(item,'Failed','=Error text must remain text')
    from openpyxl import load_workbook
    workbook=load_workbook(path)
    try:
        sheet=workbook['Candidates']
        headers={cell.value:cell.column for cell in sheet[1]}
        assert sheet.cell(2,headers['Status']).value=='Failed'
        error=sheet.cell(2,headers['Error'])
        assert error.value=='=Error text must remain text'
        assert error.data_type=='s'
        assert sheet['C2'].value==old['licence_number']
        assert sheet.freeze_panes=='D2'
    finally:
        workbook.close()
    assert StatusQueue(LocalTable(path)).pending()==[]


def test_google_serial_dates():
    assert google_dates({'date_from':46402})['date_from']==date(2027,1,15)


def test_name_only_centres_use_exact_verified_registry(registry):
    centres=centre_records([(2,{'centre_name':'Chelmsford'})],registry)
    assert list(centres)==['gb-chelmsford']
    with pytest.raises(InputError):
        centre_records([(2,{'centre_name':'Chelmsford made up'})],registry)
    assert list(centre_records([(2,{'centre_name':'Brentwood'})],registry))==['gb-brentwood-london']


def test_error_retains_reason_redacts_profile_and_removes_browser_dom_log(profile,registry):
    queue,_=queue_for(profile)
    candidate=queue.pending()[0].candidate(registry)
    value=safe_error(RuntimeError('Timeout filling '+candidate.email+' Call log: private DOM'),candidate)
    assert 'Timeout filling' in value
    assert candidate.email not in value
    assert 'private DOM' not in value


def test_api_writes_only_target_status_cells_using_raw_input():
    class Client:
        def __init__(self):self.calls=[]
        def request(self,*args,**kwargs):self.calls.append((args,kwargs));return {}
    client=Client()
    table=SheetTable(client,'sheet-id','Sheet1',0,28)
    table.write_cells([(1,29,'Status'),(1,30,'Error'),(2,29,'Pending')])
    assert len(client.calls)==2
    body=client.calls[1][1]['json']
    assert body['valueInputOption']=='RAW'
    assert body['data'][2]=={'range':"'Sheet1'!AC2",'values':[['Pending']]}


def test_api_error_is_actionable_without_response_dump():
    class Response:
        status_code=403
        def json(self):return {'error':{'message':'Google Sheets API has not been enabled'},'private':'secret'}
    class Session:
        def request(self,*args,**kwargs):return Response()
    with pytest.raises(InputError,match='API has not been enabled') as error:
        Sheets(None,session=Session()).request('GET','sheet-id')
    assert 'secret' not in str(error.value)


def test_duplicate_licences_fail_without_starting_runner(profile,registry,tmp_path):
    queue,table=queue_for(profile,profile)
    store=Store(tmp_path)
    try:
        run_queue(queue,registry,lambda c,r:pytest.fail('duplicate licence executed'),store)
        assert all(r['Status']=='Failed' for r in table.records)
        assert all('duplicate licence' in r['Error'] for r in table.records)
    finally:
        store.close()


def test_unexpected_runner_failure_is_saved_and_next_row_runs(profile,registry,tmp_path):
    queue,table=queue_for(profile,{**profile,'licence_number':'DEMO-LICENCE-02'})
    store=Store(tmp_path)
    try:
        def runner(candidate,run_id):
            if candidate.candidate_id=='ROW-2':
                raise RuntimeError('Calendar control was not found')
            return {'status':'CANDIDATE_DETAILS_COMPLETE'}
        run_queue(queue,registry,runner,store)
        assert table.records[0]['Status']=='Failed'
        assert 'Calendar control was not found' in table.records[0]['Error']
        assert table.records[1]['Status']=='In Progress'
        assert store.db.execute('SELECT COUNT(*) FROM locks').fetchone()[0]==0
    finally:
        store.close()


def test_cli_google_prepare_uses_authenticated_tables_without_browser(monkeypatch,tmp_path,profile):
    from testflow import cli
    candidate_table=Table([profile])
    centre_table=Table([{'centre_name':'Brentwood (London)'}])
    class Client:
        def __init__(self,path):pass
        def table(self,url,preferred,required):
            return centre_table if preferred=='Centres' else candidate_table
    monkeypatch.setattr(cli,'Sheets',Client)
    monkeypatch.setattr(cli,'sync_playwright',lambda:pytest.fail('prepare opened browser'))
    assert cli.main(['--input-source','google','--prepare-queue','--data-dir',str(tmp_path)])==0
    assert candidate_table.records[0]['Status']=='Pending'
    assert all(column>len(profile) for _,column,_ in candidate_table.writes)


def test_cli_no_pending_rows_never_launches_browser(monkeypatch,tmp_path,profile):
    from testflow import cli
    candidate_table=Table([{**profile,'Status':'Completed','Error':''}])
    centre_table=Table([{'centre_name':'Brentwood (London)'}])
    class Client:
        def __init__(self,path):pass
        def table(self,url,preferred,required):
            return centre_table if preferred=='Centres' else candidate_table
    monkeypatch.setattr(cli,'Sheets',Client)
    monkeypatch.setattr(cli,'sync_playwright',lambda:pytest.fail('empty queue opened browser'))
    assert cli.main(['--input-source','google','--data-dir',str(tmp_path)])==0


def test_cli_invalid_row_records_error_without_launching_browser(monkeypatch,tmp_path,profile):
    from testflow import cli
    candidate_table=Table([{**profile,'email':'invalid'}])
    centre_table=Table([{'centre_name':'Brentwood (London)'}])
    class Client:
        def __init__(self,path):pass
        def table(self,url,preferred,required):
            return centre_table if preferred=='Centres' else candidate_table
    monkeypatch.setattr(cli,'Sheets',Client)
    monkeypatch.setattr(cli,'sync_playwright',lambda:pytest.fail('invalid row opened browser'))
    assert cli.main(['--input-source','google','--base-url','http://127.0.0.1:8765/',
                     '--data-dir',str(tmp_path),'--results-dir',str(tmp_path/'results')])==1
    assert candidate_table.records[0]['Status']=='Failed'
    assert 'Invalid email' in candidate_table.records[0]['Error']
