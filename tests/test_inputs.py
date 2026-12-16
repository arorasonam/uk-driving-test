from datetime import datetime, timezone
from pathlib import Path
import json
import pytest
from pydantic import ValidationError
from testflow.excel import load_candidates, load_centres
from testflow.models import Candidate, InputError
from testflow.store import Store, BusyLicence
from testflow.cli import validate_url

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def centres():
    return load_centres(ROOT / 'input' / 'Driving_Test_Centres.xlsx')


@pytest.fixture
def candidate(centres):
    return load_candidates(ROOT / 'input' / 'Driving_Test_Candidates.xlsx', centres, demo=True)[0]


def test_any_available_date_respects_date_bounds_and_time_limits(candidate):
    row={**candidate.model_dump(),'date_from':'2027-04-18','date_to':'2027-04-18','allowed_weekdays':''}
    restricted=Candidate.model_validate(row)
    assert Candidate.model_validate({**row,'any_available_date':''}).any_available_date is False
    flexible=Candidate.model_validate({**row,'any_available_date':'Yes'})
    instant=datetime(2027,4,27,8,7,tzinfo=timezone.utc)
    assert not restricted.accepts(instant)
    assert not flexible.accepts(instant)
    assert flexible.accepts(datetime(2027,4,18,8,7,tzinfo=timezone.utc))
    assert not flexible.accepts(datetime(2027,4,27,16,0,tzinfo=timezone.utc))
    assert not flexible.accepts(datetime(2000,1,1,9,7,tzinfo=timezone.utc))


def test_read_actual_workbooks_and_isolated_demo(centres, candidate):
    assert len(centres) == 320
    assert candidate.candidate_id == 'DEMO-001'
    assert candidate.phone_number == '07700 900123'
    assert centres[candidate.preferred_centre_id].dvsa_centre_id == '100'


def test_dates_times_and_uk_timezone(candidate):
    # Captured 09:07 BST, not 08:07 local time.
    assert candidate.accepts(datetime(2027, 4, 27, 8, 7, tzinfo=timezone.utc))
    assert not candidate.accepts(datetime(2027, 4, 27, 9, 7, tzinfo=timezone.utc))
    assert not candidate.accepts(datetime(2027, 4, 28, 8, 7, tzinfo=timezone.utc))


@pytest.mark.parametrize('value',['',None,[]])
def test_blank_weekdays_accept_any_day_in_date_and_time_window(candidate,value):
    flexible=Candidate.model_validate({**candidate.model_dump(),'allowed_weekdays':value,'date_to':'2027-04-29'})
    assert flexible.accepts(datetime(2027,4,28,8,7,tzinfo=timezone.utc))
    assert not flexible.accepts(datetime(2027,4,30,8,7,tzinfo=timezone.utc))
    assert not flexible.accepts(datetime(2027,4,28,15,7,tzinfo=timezone.utc))


def test_weekday_column_can_be_omitted(candidate):
    data=candidate.model_dump()
    data.pop('allowed_weekdays')
    data.pop('selection_policy')
    flexible=Candidate.model_validate(data)
    assert flexible.allowed_weekdays==[]
    assert flexible.selection_policy=='centre_first'


def test_postcode_search_needs_no_preferred_centre(candidate):
    data=candidate.model_dump()
    data.pop('preferred_centre_id')
    data.update(search_location='RM8',additional_centre_ids='',time_from='',time_to='',selection_policy='')
    nearby=Candidate.model_validate(data)
    assert nearby.centre_ids==[]
    assert nearby.search_location=='RM8'
    assert nearby.time_from.isoformat()=='00:00:00'
    assert nearby.time_to.isoformat()=='23:59:59'
    assert nearby.selection_policy=='centre_first'


def test_blank_search_location_uses_candidate_postcode(candidate):
    nearby=Candidate.model_validate({**candidate.model_dump(),'search_location':'','preferred_centre_id':''})
    assert nearby.search_location==candidate.postcode
    assert nearby.centre_ids==[]


@pytest.mark.parametrize('update',[
    {'date_to':'2027-01-01'}, {'time_to':'08:00'}, {'allowed_weekdays':'Tue;Tue'},
    {'additional_centre_ids':'gb-brentwood-london'}, {'email':'invalid'},
    {'special_requirements':True}, {'special_requirement_codes':'UNKNOWN'}, {'phone_number':'123'},
])
def test_invalid_candidate_records_rejected(candidate, update):
    with pytest.raises(ValidationError):
        Candidate.model_validate({**candidate.model_dump(), **update})


def test_licence_lock_across_two_local_process_connections(tmp_path, candidate):
    a, b = Store(tmp_path), Store(tmp_path)
    try:
        first = a.acquire(candidate)
        with pytest.raises(BusyLicence):
            b.acquire(candidate)
        a.release(first)
        second = b.acquire(candidate)
        assert first != second
        b.release(second)
        assert candidate.licence_number.get_secret_value().encode() not in (tmp_path / 'runs.sqlite3').read_bytes()
    finally:
        a.close()
        b.close()


@pytest.mark.parametrize('url,mode',[
    ('https://example.com','local'), ('file:///tmp/start.html','local'),
    ('http://driverpracticaltest.dvsa.gov.uk/application','website'),
    ('https://driverpracticaltest.dvsa.gov.uk.evil.test/application','website'),
    ('https://user:pass@driverpracticaltest.dvsa.gov.uk/application','website'),
])
def test_entry_origin_restrictions(url,mode):
    with pytest.raises(InputError):
        validate_url(url,mode)


def test_sanitized_pages_have_no_original_scripts_or_prefilled_profiles():
    for path in (ROOT/'fixtures/pages').glob('*.html'):
        text=path.read_text()
        assert ('src="/payment-fixture.js"' if path.name=='payment.html' else 'src="/fixture.js"') in text
        assert 'src="./flow.js"' not in text
        assert 'queueclient.min.js' not in text
        assert '_Incapsula_Resource' not in text
        if path.name!='payment.html':
            assert 'name="cardNumber"' not in text
    metadata=json.loads((ROOT/'fixtures/metadata.json').read_text())
    assert len(metadata['slots'])==1
    assert metadata['slots'][0]['centre_code']=='100'
