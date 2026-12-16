from datetime import date, time, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import time as clock
from zoneinfo import ZoneInfo
import pytest
from playwright.sync_api import sync_playwright
from testflow.automation import Workflow, WorkflowStop
from testflow.cli import restrict_network, process
from testflow.store import Store
from testflow.excel import load_candidates, load_centres
from testflow.models import Candidate
from testflow.server import serve

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def environment():
    centres=load_centres(ROOT/'input/Driving_Test_Centres.xlsx')
    candidate=load_candidates(ROOT/'input/Driving_Test_Candidates.xlsx',centres,demo=True)[0]
    selectors=json.loads((ROOT/'config/selectors.json').read_text())
    with serve() as url, sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        yield browser,url,centres,candidate,selectors
        browser.close()


@pytest.fixture
def setup(environment):
    browser,url,centres,candidate,selectors=environment
    context=browser.new_context(timezone_id='Europe/London',service_workers='block')
    counts=restrict_network(context,url,'local')
    page=context.new_page();page.set_default_timeout(5000)
    events=[]
    workflow=Workflow(page,candidate,centres,selectors,lambda status,message:events.append((status,message)),stop_at='candidate')
    yield workflow,page,url,context,counts,events
    context.close()


def test_payment_handover_callback_runs_with_payment_browser_still_open(environment,tmp_path):
    browser,url,centres,candidate,selectors=environment
    settings=SimpleNamespace(results_dir=tmp_path/'results',mode='local',demo=True,
        headless=True,close=True,screenshot=False,connect_url=None,manual_timeout=2,
        stop_at='payment',pause_local_declaration=False,accept_learner_declaration=False)
    store=Store(tmp_path/'store')
    calls=[]
    def handover(result):
        payment_pages=[page for context in browser.contexts for page in context.pages
                       if page.url.endswith('/payment.html')]
        assert len(payment_pages)==1
        assert payment_pages[0].locator('#payment-card-number').input_value()==''
        assert result['status']=='PAYMENT_HANDOVER'
        calls.append(result['selection']['starts_at_uk'])
    try:
        result=process(browser,candidate,centres,settings,store,url,selectors,on_handover=handover)
        assert result['status']=='PAYMENT_HANDOVER'
        assert len(calls)==1
        assert result['browser_closed'] is True
    finally:
        store.close()


def test_six_steps_fill_actual_saved_dom_and_stop_before_payment(setup):
    workflow,page,url,_,_,events=setup
    result=workflow.run(url)
    assert result['completed_steps']==[1,2,3,4,5,6]
    assert result['status']=='CANDIDATE_DETAILS_COMPLETE'
    assert result['selection']['centre_name']=='Brentwood (London)'
    assert '09:07:00+01:00' in result['selection']['starts_at_uk']
    assert page.url.endswith('/candidate.html')
    expected={'title':'Mx','firstName':'Alex','surname':'Example','addressLine1':'10 Example Road',
              'addressLine2':'','addressLine3':'','town':'Example Town','county':'','postcode':'DEMO 1',
              'emailAddress':'alex.example@example.com','confirmEmailAddress':'alex.example@example.com','contactNumber':'07700 900123'}
    for name,value in expected.items():
        assert page.locator(f'[name="{name}"]').input_value()==value
    state=page.evaluate('JSON.parse(sessionStorage.getItem("excelTestFlow"))')
    assert state['driverLicenceNumber']=='DEMO-LICENCE-01'
    assert state['preferredTestDate']=='27/04/27'
    assert state['slotTime']=='1808813220000'
    assert 'DEMO-LICENCE-01' not in str(events)


def test_payment_handover_shows_saved_card_page_without_filling_or_submitting(setup):
    workflow,page,url,*_=setup
    workflow.stop_at='payment'
    result=workflow.run(url)
    assert result['status']=='PAYMENT_HANDOVER' and not result['booking_confirmed']
    assert result['payment_submitted'] is False
    assert page.locator('[data-payment-handover]').is_visible()
    assert page.url.endswith('/payment.html')
    for selector in ['#payment-card-number','#payment-cardholder-name','#payment-security-code']:
        assert page.locator(selector).is_visible()
        assert page.locator(selector).input_value()==''
    assert page.locator('#paymentSubmit').is_disabled()
    assert all(value=='' for value in page.locator('input[type=hidden]').evaluate_all('(nodes)=>nodes.map(n=>n.value)'))
    assert page.locator('form').evaluate('(form)=>form.dispatchEvent(new Event("submit",{bubbles:true,cancelable:true}))') is False
    assert page.url.endswith('/payment.html')


def test_explicit_self_service_option_automates_checkbox_through_payment(setup):
    workflow,page,url,_,_,events=setup
    workflow.mode='website'
    workflow.accept_learner_declaration=True
    workflow.stop_at='payment'
    # Website branch, entirely against local captured fixtures. No real DVSA.
    page.goto(url+'/type.html')
    result=workflow.run(url,navigate=False)
    assert result['status']=='PAYMENT_HANDOVER'
    assert result['completed_steps']==[1,2,3,4,5,6]
    assert not any(status=='WAITING_FOR_USER' for status,_ in events)
    assert sum(status=='DECLARATION_AUTHORISED' for status,_ in events)==1
    assert page.evaluate('JSON.parse(sessionStorage.getItem("excelTestFlow"))["candidate-declaration"]') is True
    assert page.locator('#payment-card-number').input_value()==''
    assert result['booking_confirmed'] is False
    assert result['payment_submitted'] is False
    assert page.locator('#paymentSubmit').is_disabled()


def test_date_filter_does_not_silently_choose_april_for_january(setup):
    workflow,page,url,*_=setup
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),'date_from':date(2027,1,1),'date_to':date(2027,1,31)})
    with pytest.raises(WorkflowStop) as error:
        workflow.run(url)
    assert error.value.status=='NO_MATCH'
    assert not page.locator('input[name=slotTime]:checked').count()


def test_any_available_date_keeps_date_from_for_initial_dvsa_search(setup):
    workflow,page,url,*_=setup
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'date_from':'2027-04-18', 'date_to':'2027-04-27',
        'any_available_date':'Yes', 'allowed_weekdays':''})
    workflow.run(url)
    state=page.evaluate('JSON.parse(sessionStorage.getItem("excelTestFlow"))')
    assert state['preferredTestDate']=='18/04/27'


def test_preferred_unavailable_centre_then_approved_fallback(setup):
    workflow,page,url,*_=setup
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'preferred_centre_id':'gb-loughton-london','additional_centre_ids':['gb-brentwood-london']})
    result=workflow.run(url)
    assert result['selection']['centre_id']=='gb-brentwood-london'


def test_unmatched_approved_centre_is_not_reported_as_calendar_unavailability(setup):
    workflow,page,url,*_=setup
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'search_location':'Chelmsford','preferred_centre_id':'gb-chelmsford','additional_centre_ids':[]})
    with pytest.raises(WorkflowStop) as error:
        workflow.run(url)
    assert error.value.status=='NO_APPROVED_CENTRE'
    assert 'No appointment calendar was inspected' in str(error.value)
    assert 4 not in workflow.completed
    assert workflow.selection is None


def test_conditional_fields_are_filled_from_excel_model(setup):
    workflow,page,url,*_=setup
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'extended_test':True,'special_requirements':True,'welsh_speaking_examiner':True,
        'special_requirement_codes':['dyslexia','hardOfHearing'],'instructor_reference':'123456'})
    workflow.run(url)
    state=page.evaluate('JSON.parse(sessionStorage.getItem("excelTestFlow"))')
    assert state['extendedTest']=='true'
    assert state['specialNeeds']=='true'
    assert state['welsh-examiner'] is True
    assert state['special-needs-dyslexia'] is True
    assert state['special-needs-hearing'] is True
    assert state['instructorPRN']=='123456'


def test_network_guard_blocks_offline_egress(setup):
    _,page,url,_,counter,_=setup
    page.goto(url)
    response=page.evaluate('fetch("https://example.com/").then(()=>true).catch(()=>false)')
    assert response is False


def test_error_16_stops_without_any_fill(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    page.set_content('<h1>Access Denied</h1><h2>Error 16</h2><input name=licence>')
    with pytest.raises(WorkflowStop) as error:workflow.guard()
    assert error.value.status=='BLOCKED'
    assert page.locator('input').input_value()==''


@pytest.mark.parametrize('apostrophe',["'",'’'])
def test_dvsa_category_restriction_stops_before_further_input(setup,apostrophe):
    workflow,page,url,*_=setup
    page.goto(url)
    page.set_content(f'<h1>Choose type of test</h1><div class="error">You can{apostrophe}t book a test for this category. '
                     'Please choose another type of test or contact the DVSA on 0300 200 1122 for further details.</div>'
                     '<input name="driverLicenceNumber">')
    with pytest.raises(WorkflowStop) as error:
        workflow.fill(workflow.loc('licence_number'),'DEMO-LICENCE-01','licence_number')
    assert error.value.status=='ONLINE_ACCESS_RESTRICTED'
    assert '0300 200 1122' in str(error.value)
    assert page.locator('input').input_value()==''


def test_error_15_after_start_now_is_reported_as_blocked(setup):
    workflow,page,url,context,*_=setup
    context.route('**/test-landing.html', lambda route: route.fulfill(
        content_type='text/html', body='<h1>Book your driving test</h1><a href="/test-blocked.html">Start now</a>'))
    context.route('**/test-blocked.html', lambda route: route.fulfill(
        content_type='text/html', body='<h1>Loading</h1><input name="licence"><script>'
        'setTimeout(()=>document.querySelector("h1").textContent="Access Denied: Error 15",250)</script>'))
    with pytest.raises(WorkflowStop) as error:
        workflow.run(url+'/test-landing.html')
    assert error.value.status=='BLOCKED'
    assert 'Error 15' in str(error.value)
    assert workflow.completed==[]
    assert page.locator('input').input_value()==''


def test_attach_reuses_tab_without_navigation_and_leaves_it_open(setup,tmp_path,monkeypatch):
    workflow,page,url,context,*_=setup
    context.route('**/application',lambda route:route.fulfill(content_type='text/html',body='<h1>Test type</h1>'))
    page.goto('https://driverpracticaltest.dvsa.gov.uk/application')
    original_pages=list(context.pages)
    def run_existing(worker,base_url,navigate=True):
        assert worker.page is page
        assert navigate is False
        assert worker.page.url=='https://driverpracticaltest.dvsa.gov.uk/application'
        return {'status':'PAYMENT_HANDOVER'}
    monkeypatch.setattr(Workflow,'run',run_existing)
    settings=SimpleNamespace(results_dir=tmp_path/'results',mode='website',demo=False,
        connect_url='http://127.0.0.1:9222',manual_timeout=180,stop_at='payment',
        pause_local_declaration=False,screenshot=False,headless=False,close=False)
    store=Store(tmp_path/'data')
    try:
        result=process(context.browser,workflow.candidate,workflow.centres,settings,store,url,workflow.s)
    finally:
        store.close()
    assert result['status']=='PAYMENT_HANDOVER'
    assert result['browser_closed'] is False
    assert context.pages==original_pages
    assert not page.is_closed()


def test_attach_to_later_step_does_not_reload_or_fill(setup):
    workflow,page,url,*_=setup
    page.goto(url+'/candidate.html')
    before=page.url
    with pytest.raises(WorkflowStop) as error:
        workflow.run(url,navigate=False)
    assert error.value.status=='ATTACH_ERROR'
    assert page.url==before
    assert page.locator('#details-first-names').input_value()==''


def test_manual_challenge_pauses_without_solving(setup):
    workflow,page,url,_,_,events=setup
    page.goto(url);page.set_content('<h1>Security verification</h1><div class=h-captcha>Human intervention required</div>')
    workflow.manual_timeout=0.1
    with pytest.raises(WorkflowStop) as error:workflow.guard()
    assert error.value.status=='USER_ACTION_REQUIRED'
    assert events[0][0]=='WAITING_FOR_USER'


def test_learner_ticks_declaration_bot_continues_to_payment(setup):
    workflow,page,url,_,_,events=setup
    workflow.pause_local=True
    workflow.stop_at='payment'
    # The simulated operator only ticks the checkbox on the local fixture.
    # Workflow must observe consent and submit Continue exactly once.
    page.add_init_script('''document.addEventListener('DOMContentLoaded',()=>{
        if(location.pathname==='/declaration.html'){
          window.addEventListener('submit',()=>sessionStorage.setItem('declarationSubmitCount',
            String(Number(sessionStorage.getItem('declarationSubmitCount')||0)+1)),true);
          setTimeout(()=>{
            document.querySelector('#candidate-declaration').checked=true;
          },4000);
        }
    });''')
    result=workflow.run(url)
    assert result['status']=='PAYMENT_HANDOVER'
    assert any(status=='RESUMING' for status,_ in events)
    assert sum(status=='CONTINUING' for status,_ in events)==1
    assert page.evaluate('sessionStorage.getItem("declarationSubmitCount")')=='1'
    assert result['completed_steps']==[1,2,3,4,5,6]
    assert page.locator('#payment-card-number').input_value()==''


def test_unchecked_declaration_is_never_accepted_by_bot(setup):
    workflow,page,url,*_=setup
    page.goto(url+'/declaration.html')
    workflow.manual_timeout=0.6
    with pytest.raises(WorkflowStop) as error:
        workflow.wait_for_declaration()
    assert error.value.status=='USER_ACTION_REQUIRED'
    assert not page.locator('#candidate-declaration').is_checked()
    assert page.url.endswith('/declaration.html')


def test_checked_declaration_near_end_of_three_second_window_continues(setup):
    workflow,page,url,_,_,events=setup
    page.goto(url+'/declaration.html')
    workflow.declaration_timeout=3
    page.evaluate("setTimeout(() => document.querySelector('#candidate-declaration').click(), 2400)")
    workflow.wait_for_declaration()
    assert workflow.loc('licence_number').is_visible()
    assert any(status=='DECLARATION_STATE' and 'checked=True' in message for status,message in events)
    assert sum(status=='CONTINUING' for status,_ in events)==1


def test_operator_can_still_click_declaration_continue_manually(setup):
    workflow,page,url,_,_,events=setup
    page.goto(url+'/declaration.html')
    page.evaluate('''setTimeout(()=>{
        document.querySelector('#candidate-declaration').checked=true;
        document.querySelector('#candidate-declaration-submit').click();
    },250)''')
    workflow.wait_for_declaration()
    assert workflow.loc('licence_number').is_visible()
    assert not any(status=='CONTINUING' for status,_ in events)


def test_licence_detection_uses_captured_name_if_id_changed(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    page.set_content('<input id="driving-licence" hidden><input name="driverLicenceNumber" id="different-id">')
    workflow.wait_manual('LEARNER_DECLARATION',lambda:workflow.loc('licence_number').is_visible())
    workflow.fill(workflow.loc('licence_number'),'DEMO-LICENCE-01','licence_number')
    assert page.locator('#different-id').input_value()=='DEMO-LICENCE-01'


def test_manual_wait_detects_security_block_instead_of_timing_out(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    page.set_content('<h1>Access Denied</h1><h2>Error 15</h2>')
    with pytest.raises(WorkflowStop) as error:
        workflow.wait_manual('LEARNER_DECLARATION',lambda:False)
    assert error.value.status=='BLOCKED'


def test_declaration_timeout_explains_missing_next_screen(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    page.set_content('<h1>Unrecognised next screen</h1>')
    workflow.manual_timeout=0.1
    with pytest.raises(WorkflowStop) as error:
        workflow.wait_manual('LEARNER_DECLARATION',lambda:workflow.loc('licence_number').is_visible())
    assert error.value.status=='USER_ACTION_REQUIRED'
    assert 'driving-licence field was not detected' in str(error.value)


def test_manual_navigation_with_body_absent_over_five_seconds_resumes(setup):
    workflow,page,url,_,_,events=setup
    page.goto(url)
    # Reproduce the client's 5000ms inner_text timeout without external access.
    # A navigation gap lasts longer than the old hard-coded five-second wait.
    page.evaluate('''()=>{
        document.body.remove();
        setTimeout(()=>{
            const body=document.createElement('body');
            body.innerHTML='<h1>Licence details</h1><input id="driving-licence" name="driverLicenceNumber">';
            document.documentElement.append(body);
        },5500);
    }''')
    workflow.manual_timeout=12
    started=clock.monotonic()
    workflow.wait_manual('LEARNER_DECLARATION',lambda:workflow.loc('licence_number').is_visible())
    assert clock.monotonic()-started>=5
    assert events[-1][0]=='RESUMING'
    assert any('page is loading' in message for _,message in events)
    workflow.fill(workflow.loc('licence_number'),'DEMO-LICENCE-01','licence_number')
    assert page.locator('#driving-licence').input_value()=='DEMO-LICENCE-01'


def test_missing_body_expires_manual_wait_not_page_error(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    page.evaluate('document.body.remove()')
    workflow.manual_timeout=1
    with pytest.raises(WorkflowStop) as error:
        workflow.wait_manual('LEARNER_DECLARATION',lambda:False)
    assert error.value.status=='USER_ACTION_REQUIRED'
    assert 'page is loading' in str(error.value)


def test_manual_captcha_completion_resumes_without_solving(setup):
    workflow,page,url,_,_,events=setup
    page.goto(url)
    page.set_content('<h1>Verification</h1><div class="h-captcha">Manual challenge</div>')
    # Test-only stand-in for the human finishing verification. No real CAPTCHA.
    page.evaluate('setTimeout(()=>document.querySelector(".h-captcha").remove(),250)')
    workflow.guard()
    assert [status for status,_ in events]==['WAITING_FOR_USER','RESUMING']


@pytest.mark.parametrize('policy,expected',[('centre_first','gb-loughton-london'),('earliest','gb-brentwood-london')])
def test_ranking_with_two_explicit_test_calendars(setup,policy,expected):
    workflow,page,url,context,*_=setup
    # Test-only additional calendar. This does not change the distributed captured fixture inventory.
    import re
    more = (ROOT/'fixtures/pages/centres-more.html').read_text()
    more = re.sub(r'(<h4>Loughton \(London\)</h4>\s*<h5>).*?(</h5>)',
                  r'\g<1> – available tests around 27/04/2027\2', more, count=1)
    context.route('**/centres-more.html', lambda route: route.fulfill(status=200, content_type='text/html', body=more))
    alternate=workflow.centres['gb-loughton-london']
    code=alternate.dvsa_centre_id
    body=(ROOT/'fixtures/pages/available.html').read_text().replace('Brentwood (London)',alternate.centre_name)
    body=body.replace('1808813220000','1808816820000').replace('9:07am','10:07am')
    context.route(f'**/unavailable.html?centre={code}',lambda route:route.fulfill(status=200,content_type='text/html',body=body))
    script=(ROOT/'fixtures/fixture.js').read_text().replace(
        "page=location.pathname.split('/').pop()||'start.html'",
        "page=(location.pathname.endsWith('/unavailable.html')?'available.html':location.pathname.split('/').pop()||'start.html')")
    context.route('**/fixture.js',lambda route:route.fulfill(status=200,content_type='application/javascript',body=script))
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'preferred_centre_id':alternate.centre_id,'additional_centre_ids':['gb-brentwood-london'],
        'time_to':time(11,0),'selection_policy':policy})
    try:
        result=workflow.run(url)
    except WorkflowStop as error:
        pytest.fail(f'Test calendar stopped with {error.status}: URL={page.url}; headings={page.locator("h1").all_text_contents()}')
    assert result['selection']['centre_id']==expected


def test_manually_completed_challenge_is_not_replayed(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    page.set_content('<h1>Booking form</h1><div class=h-captcha>Completed challenge</div><textarea name=h-captcha-response hidden>fixture-response-only</textarea>')
    workflow.guard()


def test_exact_calendar_name_not_prefix_match(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    page.set_content('<h1>Test date / time Brentwood (London) East</h1>')
    assert not workflow.calendar_matches(workflow.centres['gb-brentwood-london'])


def calendar_fixture(page, dates, next_dates=None):
    def records(values):
        return [{'day':day,'epoch':str(int(datetime.fromisoformat(day+'T'+at).replace(
            tzinfo=ZoneInfo('Europe/London')).timestamp()*1000))} for day,at in values]
    data=json.dumps(records(dates))
    following=json.dumps(records(next_dates)) if next_dates is not None else 'null'
    markup='''<h1>Test date / time Brentwood (London)</h1>
        <span class="BookingCalendar-currentMonth">April</span><span class="BookingCalendar-currentYear">2027</span>
        <a class="BookingCalendar-nav--next is-active" href="#">Next month</a>
        <table><tbody id="dates"></tbody></table><div id="slots"></div>
        <script>
        window.clickedDates=[]; window.monthClicks=0;
        let rows=SLOTS_DATA; const nextRows=NEXT_DATA;
        function show(day,recordClick){
          if(recordClick)window.clickedDates.push(day);
          const slot=rows.find(r=>r.day===day);
          document.querySelector('#slots').innerHTML=slot?'<label><input name="slotTime" type="radio" value="'+slot.epoch+'">Available</label>':'';
        }
        function render(){
          document.querySelector('#dates').innerHTML=rows.map(r=>'<tr><td class="BookingCalendar-date--bookable"><a href="#" class="BookingCalendar-dateLink" data-date="'+r.day+'">'+r.day+'</a></td></tr>').join('');
          document.querySelectorAll('[data-date]').forEach(a=>a.onclick=e=>{e.preventDefault();show(a.dataset.date,true)});
          show(rows[0]?.day,false);
        }
        document.querySelector('.BookingCalendar-nav--next').onclick=e=>{
          e.preventDefault();window.monthClicks++;
          if(nextRows){rows=nextRows;document.querySelector('.BookingCalendar-currentMonth').textContent='May';render();}
          document.querySelector('.BookingCalendar-nav--next').classList.remove('is-active');
        };
        render();
        </script>'''.replace('SLOTS_DATA',data).replace('NEXT_DATA',following)
    html,script=markup.split('<script>',1)
    page.set_content(html)
    # The fixture server blocks inline scripts via CSP. Execute test-only UI
    # behavior explicitly rather than weakening that local security header.
    page.evaluate('()=>{'+script.split('</script>',1)[0]+'}')


def test_range_search_moves_past_nonmatching_day_and_stops_at_first_slot(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'date_from':'2027-04-27','date_to':'2027-04-29','allowed_weekdays':''})
    calendar_fixture(page,[('2027-04-26','07:00'),('2027-04-27','07:00'),
                           ('2027-04-28','09:07'),('2027-04-29','09:30'),('2027-04-30','09:07')])
    slots=workflow.find_slots(workflow.centres['gb-brentwood-london'])
    assert slots[0]['date_link']=='2027-04-28'
    assert page.evaluate('window.clickedDates')==['2027-04-27','2027-04-28']
    assert page.evaluate('window.monthClicks')==0


def test_advertised_day_is_clicked_before_preloaded_slots_and_first_time_is_used(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'date_from':'2027-04-27','date_to':'2027-04-29','allowed_weekdays':''})
    centre=workflow.centres['gb-brentwood-london']
    workflow.advertised_dates[centre.centre_id]=datetime.fromisoformat('2027-04-28').date()
    calendar_fixture(page,[('2027-04-27','09:00'),('2027-04-28','09:30'),('2027-04-29','09:07')])
    page.evaluate('''()=>{document.querySelector('[data-date="2027-04-28"]').addEventListener('click',()=>{
        const later=document.querySelector('#slots input').cloneNode();
        later.value=String(Number(later.value)-600000);
        document.querySelector('#slots label').append(later);
    });}''')
    slots=workflow.find_slots(centre)
    assert slots[0]['date_link']=='2027-04-28'
    assert slots[0]['instant'].astimezone(ZoneInfo('Europe/London')).strftime('%H:%M')=='09:30'
    assert page.evaluate('window.clickedDates')==['2027-04-28']


def test_any_available_date_rejects_advertised_day_outside_range(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'date_from':'2027-04-18','date_to':'2027-04-18','any_available_date':'Yes','allowed_weekdays':''})
    centre=workflow.centres['gb-brentwood-london']
    workflow.advertised_dates[centre.centre_id]=datetime.fromisoformat('2027-04-27').date()
    calendar_fixture(page,[('2027-04-27','09:07')])
    slots=workflow.find_slots(centre)
    assert slots == []
    assert page.evaluate('window.clickedDates')==[]


def test_range_search_advances_next_month_within_bounds(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'date_from':'2027-04-27','date_to':'2027-05-02','allowed_weekdays':''})
    calendar_fixture(page,[('2027-04-27','07:00')],[('2027-05-01','09:07'),('2027-05-02','09:30')])
    slots=workflow.find_slots(workflow.centres['gb-brentwood-london'])
    assert slots[0]['date_link']=='2027-05-01'
    assert page.evaluate('window.monthClicks')==1
    assert '2027-05-02' not in page.evaluate('window.clickedDates')


def test_calendar_search_prefers_next_available_before_returning_to_centre_results(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'date_from':'2027-04-27','date_to':'2027-05-01','allowed_weekdays':'',
        'time_from':'09:00','time_to':'11:00'})
    page.set_content('''<h1>Test date / time Brentwood (London)</h1>
        <div class="BookingCalendar">
          <span class="BookingCalendar-currentMonth">April</span><span class="BookingCalendar-currentYear">2027</span>
          <a class="BookingCalendar-nav--next is-active" href="#">Next month</a>
          <a class="BookingCalendar-nav--next-avail" href="#">Next available</a>
          <table><tbody id="dates"></tbody></table>
        </div><div id="slots"></div>''')
    page.evaluate('''()=>{
      const current=[{day:'2027-04-27', epoch:'1808805600000'}];
      const following=[{day:'2027-05-01', epoch:'1809162420000'}];
      let rows=current;
      window.clickedDates=[]; window.availableClicks=0; window.monthClicks=0;
      function render(){
        document.querySelector('#dates').innerHTML=rows.map((r)=>
          '<tr><td class="BookingCalendar-date--bookable"><a class="BookingCalendar-dateLink" data-date="'+r.day+'" href="#">'+r.day+'</a></td></tr>').join('');
        document.querySelectorAll('.BookingCalendar-dateLink').forEach((link)=>link.onclick=(event)=>{
          event.preventDefault(); window.clickedDates.push(link.dataset.date);
          const row=rows.find((item)=>item.day===link.dataset.date);
          document.querySelector('#slots').innerHTML='<label><input name="slotTime" type="radio" value="'+row.epoch+'">Available</label>';
        });
        document.querySelector('#slots').innerHTML='';
      }
      document.querySelector('.BookingCalendar-nav--next').onclick=(event)=>{
        event.preventDefault(); window.monthClicks++;
      };
      document.querySelector('.BookingCalendar-nav--next-avail').onclick=(event)=>{
        event.preventDefault(); window.availableClicks++; rows=following;
        document.querySelector('.BookingCalendar-currentMonth').textContent='May'; render();
      };
      render();
    }''')
    slots=workflow.find_slots(workflow.centres['gb-brentwood-london'])
    assert slots[0]['date_link']=='2027-05-01'
    assert page.evaluate('window.availableClicks')==1
    assert page.evaluate('window.monthClicks')==0
    assert page.evaluate('window.clickedDates')==['2027-04-27','2027-05-01']


def test_no_match_does_not_go_beyond_date_to_or_repeat_search(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),'allowed_weekdays':''})
    calendar_fixture(page,[('2027-04-27','07:00'),('2027-04-28','09:07')],[('2027-05-01','09:07')])
    assert workflow.find_slots(workflow.centres['gb-brentwood-london'])==[]
    assert page.evaluate('window.clickedDates')==['2027-04-27']
    assert page.evaluate('window.monthClicks')==0


def test_dates_after_first_sixty_dom_entries_are_not_lost(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    days=[((date(2027,1,1)+timedelta(days=n)).isoformat(),'07:00') for n in range(90)]
    days.append(('2027-04-27','09:07'))
    calendar_fixture(page,days)
    slots=workflow.find_slots(workflow.centres['gb-brentwood-london'])
    assert slots[0]['date_link']=='2027-04-27'
    assert page.evaluate('window.clickedDates')==['2027-04-27']


def test_nonadvancing_next_month_control_stops_without_repeated_clicks(setup):
    workflow,page,url,*_=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),'date_to':'2027-05-01'})
    calendar_fixture(page,[('2027-04-27','07:00')])
    with pytest.raises(WorkflowStop) as error:
        workflow.find_slots(workflow.centres['gb-brentwood-london'])
    assert error.value.status=='UNSUPPORTED_CALENDAR'
    assert page.evaluate('window.monthClicks')==1


def test_service_all_dates_searched_message_has_specific_diagnostic(setup):
    workflow,page,url,_,_,events=setup
    page.goto(url)
    page.set_content('<h1>Test centre - Brentwood (London)</h1><section class="warning-summary">'
                     'We have searched all dates in this test centre. There are no tests that meet your requirements.</section>')
    assert workflow.find_slots(workflow.centres['gb-brentwood-london'])==[]
    assert events[-1][0]=='CENTRE_UNAVAILABLE'


def test_calendar_after_date_to_reports_boundary_instead_of_silent_no_match(setup):
    workflow,page,url,_,_,events=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'date_from':'2027-03-01','date_to':'2027-03-31'})
    calendar_fixture(page,[('2027-04-27','09:07')])
    assert workflow.find_slots(workflow.centres['gb-brentwood-london'])==[]
    assert events[-1][0]=='DATE_OUTSIDE_RANGE'
    assert page.evaluate('window.clickedDates')==[]


def test_weekday_restriction_explains_why_no_date_was_clicked(setup):
    workflow,page,url,_,_,events=setup
    page.goto(url)
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'date_to':'2027-04-28'})
    calendar_fixture(page,[('2027-04-28','09:07')])
    assert workflow.find_slots(workflow.centres['gb-brentwood-london'])==[]
    assert any('1 bookable date(s)' in message and '0 pass the weekday filter' in message for _,message in events)
    assert page.evaluate('window.clickedDates')==[]


def postcode_profile(workflow):
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'preferred_centre_id':'','additional_centre_ids':[],'search_location':'RM8','allowed_weekdays':''})
    workflow.centres={key:workflow.centres[key] for key in ['gb-hornchurch-london','gb-brentwood-london']}


def postcode_results(code,name,hint,more=True,script=''):
    return ('<meta charset="utf-8"><h1>Your search results</h1><a class="test-centre-details-link" id="centre-name-'+code+'" href="#">'
            '<h2>'+name+'</h2><h5>'+hint+'</h5></a>'
            +('<a id="fetch-more-centres" href="#">Show more results</a>' if more else '')
            +script+'<script src="/fixture.js"></script>')


def test_postcode_search_loads_more_when_first_page_has_no_availability(setup):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    first=postcode_results('121','Hornchurch (London)','No tests found on any date')
    second=postcode_results('100','Brentwood (London)','Available tests',more=False)
    context.route('**/centres-nearby.html',lambda route:route.fulfill(content_type='text/html',body=first))
    context.route('**/centres-more.html',lambda route:route.fulfill(content_type='text/html',body=second))
    page.goto(url+'/centres.html')
    best=workflow.find_appointment()
    assert best['centre'].centre_id=='gb-brentwood-london'
    assert sum(status=='MORE_CENTRES' for status,_ in events)==1
    assert page.evaluate('JSON.parse(sessionStorage.getItem("excelTestFlow")).testCentreName')=='RM8'


@pytest.mark.parametrize('available', [True, False])
def test_single_approved_centre_rechecks_later_results_within_one_search(setup, available):
    workflow,page,url,context,_,events=setup
    workflow.mode='website'
    workflow.candidate=Candidate.model_validate({**workflow.candidate.model_dump(),
        'preferred_centre_id':'gb-goodmayes-london','search_location':'IG1'})
    script='''<script>document.addEventListener('click',e=>{
        const more=e.target.closest('#fetch-more-centres');
        if(!more)return;
        e.preventDefault();e.stopImmediatePropagation();
        if(more.getAttribute('aria-disabled')==='true')throw new Error('Show more was already disabled');
        const link=document.querySelector('#centre-name-482');
        if(AVAILABLE){
            link.href='/goodmayes-calendar.html';
            link.querySelector('h5').textContent='Available tests';
        }
        link.insertAdjacentHTML('afterend','<a class="test-centre-details-link" id="centre-name-143"><h2>Wanstead (London)</h2></a>');
        more.setAttribute('aria-disabled','true');
    },true)</script>'''.replace('AVAILABLE', 'true' if available else 'false')
    first=postcode_results('482','Goodmayes (London)','No tests found on any date',script=script)
    searches=[]

    def serve_results(route):
        searches.append(route.request.method)
        route.fulfill(content_type='text/html',body=first)

    context.route('**/centres-nearby.html',serve_results)
    appointment=int(datetime(2027,4,27,9,7,tzinfo=ZoneInfo('Europe/London')).timestamp()*1000)
    context.route('**/goodmayes-calendar.html',lambda route:route.fulfill(content_type='text/html',
        body=f'<h1>Goodmayes (London)</h1><input type="radio" name="slotTime" value="{appointment}">'))
    page.goto(url+'/centres.html')
    if available:
        assert workflow.find_appointment()['centre'].centre_id=='gb-goodmayes-london'
    else:
        with pytest.raises(WorkflowStop) as error:
            workflow.find_appointment()
        assert error.value.status=='NO_MATCH'
    assert searches==['GET']
    assert sum(status=='MORE_CENTRES' for status,_ in events)==1


@pytest.mark.parametrize(('network', 'failure', 'buttons'), [
    (None, None, ['Continue after Wi-Fi switch']),
    ('Demo saved network', None, []),
    ('Demo saved network', 'macOS did not confirm the switch.', ['Continue after Wi-Fi switch']),
])
def test_local_show_more_wifi_switch_on_list_two(environment, tmp_path, monkeypatch, network, failure, buttons):
    browser,url,centres,_,selectors=environment
    candidate=load_candidates(ROOT/'input/Driving_Test_Candidates.xlsx',centres,demo=True,demo_show_more=True)[0]
    settings=SimpleNamespace(results_dir=tmp_path/'results',mode='local',demo=True,demo_show_more=True,
        pause_for_wifi=True,demo_wifi_network=network,headless=True,close=True,screenshot=False,connect_url=None,
        manual_timeout=10,stop_at='candidate',pause_local_declaration=False)
    confirmations=[]
    switches=[]
    list_requests=[]

    def switch_wifi(target):
        switches.append(target)
        assert list_requests==[2]
        return failure

    monkeypatch.setattr('testflow.cli.switch_demo_wifi', switch_wifi)

    def new_context(**options):
        context=browser.new_context(**options)

        def record_list_request(request):
            for number in (2, 3):
                if request.url == f'{url}/centres-more.html?batch={number}':
                    list_requests.append(number)

        context.on('request', record_list_request)
        context.add_init_script('''document.addEventListener('DOMContentLoaded', () => {
            const dialog = document.querySelector('#fixture-wifi-pause');
            if (dialog) new MutationObserver(() => {
                if (dialog.open && !dialog.hasAttribute('data-confirmed') && !dialog.querySelector('button').hidden) {
                    console.log('Wi-Fi pause ready');
                }
            }).observe(dialog, {subtree: true, attributeFilter: ['open', 'data-confirmed', 'hidden']});
        });''')

        def observe_page(page):
            def confirm(message):
                if message.text == 'Wi-Fi pause ready':
                    dialog=page.get_by_role('dialog',name='Paused for Wi-Fi switch')
                    assert dialog.is_visible() and not page.locator('#manage-cookies-message').count()
                    button=dialog.get_by_role('button')
                    confirmations.append(button.inner_text())
                    button.click()

            page.on('console',confirm)

        context.on('page',observe_page)
        return context

    store=Store(tmp_path/'store')
    try:
        result=process(SimpleNamespace(new_context=new_context),candidate,centres,settings,store,url,selectors)
    finally:
        store.close()

    assert confirmations==buttons
    assert switches==([network] if network else [])
    assert list_requests==([2, 2, 3, 3] if network and failure is None else [2, 3, 3])
    assert result['status']=='CANDIDATE_DETAILS_COMPLETE'
    assert result['selection']['centre_id']=='gb-brentwood-london'


def test_postcode_show_more_recovers_a_disconnected_results_navigation(setup):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    first=postcode_results('121','Hornchurch (London)','No tests found on any date')
    second=postcode_results('100','Brentwood (London)','Available tests',more=False)
    context.route('**/centres-nearby.html',lambda route:route.fulfill(content_type='text/html',body=first))
    requests=[]

    def more_results(route):
        requests.append(route.request.method)
        if len(requests)<3:
            route.abort('internetdisconnected')
        else:
            route.fulfill(content_type='text/html',body=second)

    context.route('**/centres-more.html',more_results)
    page.goto(url+'/centres.html')
    best=workflow.find_appointment()
    assert best['centre'].centre_id=='gb-brentwood-london'
    assert requests==['GET','GET','GET']
    assert [status for status,_ in events if status in {'MORE_CENTRES','WAITING_FOR_CONNECTION','RESUMING'}]==[
        'MORE_CENTRES','WAITING_FOR_CONNECTION','RESUMING']


@pytest.mark.parametrize(('method', 'service_status', 'expected_stop'), [
    ('GET', None, None),
    ('GET', 429, 'SEARCH_LIMIT'),
    ('POST', None, 'CONNECTION_INTERRUPTED'),
])
def test_postcode_show_more_ajax_recovery(setup, method, service_status, expected_stop):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    script='''<script>document.addEventListener('click', async e=>{
        if(!e.target.closest('#fetch-more-centres'))return;
        e.preventDefault();e.stopImmediatePropagation();
        const response=await fetch('/next-centres', {method: 'REQUEST_METHOD'});
        if(!response.ok)return;
        const link=document.querySelector('a.test-centre-details-link');
        link.id='centre-name-100';link.href='/available.html?centre=100';
        link.querySelector('h2').textContent='Brentwood (London)';
        link.querySelector('h5').textContent='Available tests';
        document.querySelector('#fetch-more-centres').remove();
    },true)</script>'''.replace('REQUEST_METHOD', method)
    first=postcode_results('121','Hornchurch (London)','No tests found on any date',script=script)
    result_requests=[]
    ajax_requests=[]

    def initial_results(route):
        result_requests.append(route.request.method)
        route.fulfill(content_type='text/html',body=first)

    def next_results(route):
        ajax_requests.append(route.request.method)
        if service_status:
            route.fulfill(status=service_status,body='Search limit reached')
        elif len(ajax_requests)==1:
            route.abort('internetdisconnected')
        else:
            route.fulfill(status=200)

    context.route('**/centres-nearby.html',initial_results)
    context.route('**/next-centres',next_results)
    page.goto(url+'/centres.html')
    if expected_stop:
        with pytest.raises(WorkflowStop) as error:
            workflow.find_appointment()
        assert error.value.status==expected_stop
        assert result_requests==['GET']
        assert ajax_requests==[method]
        assert not any(status=='WAITING_FOR_CONNECTION' for status,_ in events)
    else:
        assert workflow.find_appointment()['centre'].centre_id=='gb-brentwood-london'
        assert result_requests==ajax_requests==['GET','GET']
        assert sum(status=='WAITING_FOR_CONNECTION' for status,_ in events)==1


def test_postcode_search_does_not_load_more_after_first_page_match(setup):
    workflow,page,url,_,_,events=setup
    postcode_profile(workflow)
    page.goto(url+'/centres.html')
    best=workflow.find_appointment()
    assert best['centre'].centre_id=='gb-brentwood-london'
    assert not any(status=='MORE_CENTRES' for status,_ in events)


def test_postcode_inline_unavailable_heading_and_show_more_button(setup):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    first=postcode_results('121','Hornchurch (London) – No tests found on any date','',more=False)
    first=first.replace('<h5></h5>','').replace('<script src="/fixture.js">',
        '<button type="button" onclick="location.href=\'/centres-more.html\'">Show more results</button><script src="/fixture.js">')
    second=postcode_results('100','Brentwood (London)','Available tests',more=False)
    context.route('**/centres-nearby.html',lambda route:route.fulfill(content_type='text/html',body=first))
    context.route('**/centres-more.html',lambda route:route.fulfill(content_type='text/html',body=second))
    page.goto(url+'/centres.html')
    best=workflow.find_appointment()
    assert best['centre'].centre_id=='gb-brentwood-london'
    assert any(status=='CENTRE_UNAVAILABLE' and 'Hornchurch' in message for status,message in events)
    assert sum(status=='MORE_CENTRES' for status,_ in events)==1


def test_postcode_inline_available_heading(setup):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    body=postcode_results('100','Brentwood (London) – available tests around 27/04/2027','',more=False)
    context.route('**/centres-nearby.html',lambda route:route.fulfill(content_type='text/html',body=body))
    page.goto(url+'/centres.html')
    best=workflow.find_appointment()
    assert best['centre'].centre_id=='gb-brentwood-london'
    assert workflow.advertised_dates['gb-brentwood-london'].isoformat()=='2027-04-27'
    assert not any(status=='MORE_CENTRES' for status,_ in events)


def test_postcode_search_continues_after_first_calendar_has_no_matching_slot(setup):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    first=postcode_results('121','Hornchurch (London)','Available tests')
    second=postcode_results('100','Brentwood (London)','Available tests',more=False)
    context.route('**/centres-nearby.html',lambda route:route.fulfill(content_type='text/html',body=first))
    context.route('**/centres-more.html',lambda route:route.fulfill(content_type='text/html',body=second))
    page.goto(url+'/centres.html')
    best=workflow.find_appointment()
    assert best['centre'].centre_id=='gb-brentwood-london'
    assert any(status=='CENTRE_UNAVAILABLE' for status,_ in events)
    assert sum(status=='MORE_CENTRES' for status,_ in events)==1


def test_postcode_search_skips_available_centres_outside_approved_list(setup):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    first=postcode_results('999','Unapproved Centre','Available tests')
    second=postcode_results('100','Brentwood (London)','Available tests',more=False)
    visits=[]
    context.route('**/centres-nearby.html',lambda route:route.fulfill(content_type='text/html',body=first))
    context.route('**/centres-more.html',lambda route:route.fulfill(content_type='text/html',body=second))
    context.route('**/unavailable.html?centre=999',lambda route:(visits.append(route.request.url),route.abort()))
    page.goto(url+'/centres.html')
    best=workflow.find_appointment()
    assert best['centre'].centre_id=='gb-brentwood-london'
    assert visits==[]


def test_postcode_show_more_supports_same_url_replacement_with_same_count(setup):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    script='''<script>document.addEventListener('click',e=>{
        if(!e.target.closest('#fetch-more-centres'))return;
        e.preventDefault();e.stopImmediatePropagation();
        sessionStorage.setItem('postcodeMoreClicks','1');
        const link=document.querySelector('a.test-centre-details-link');
        link.id='centre-name-100';link.href='/available.html?centre=100';
        link.querySelector('h2').textContent='Brentwood (London)';
        link.querySelector('h5').textContent='Available tests';
        document.querySelector('#fetch-more-centres').remove();
    },true)</script>'''
    first=postcode_results('121','Hornchurch (London)','No tests found on any date',script=script)
    context.route('**/centres-nearby.html',lambda route:route.fulfill(content_type='text/html',body=first))
    page.goto(url+'/centres.html')
    best=workflow.find_appointment()
    assert best['centre'].centre_id=='gb-brentwood-london'
    assert sum(status=='MORE_CENTRES' for status,_ in events)==1
    assert page.evaluate('sessionStorage.getItem("postcodeMoreClicks")')=='1'


def test_postcode_search_stops_when_show_more_does_not_load_new_centres(setup):
    workflow,page,url,context,_,events=setup
    postcode_profile(workflow)
    body=postcode_results('999','Unapproved Centre','No tests found on any date')
    context.route('**/centres-nearby.html',lambda route:route.fulfill(content_type='text/html',body=body))
    context.route('**/centres-more.html',lambda route:route.fulfill(content_type='text/html',body=body))
    page.goto(url+'/centres.html')
    with pytest.raises(WorkflowStop) as error:
        workflow.find_appointment()
    assert error.value.status=='PAGINATION_STALLED'
    assert sum(status=='MORE_CENTRES' for status,_ in events)==1


def test_postcode_search_without_centre_key_completes_to_blank_payment(setup):
    workflow,page,url,_,_,events=setup
    postcode_profile(workflow)
    workflow.mode='website'
    workflow.accept_learner_declaration=True
    workflow.stop_at='payment'
    page.goto(url+'/type.html')
    result=workflow.run(url,navigate=False)
    assert result['status']=='PAYMENT_HANDOVER'
    assert result['selection']['centre_name']=='Brentwood (London)'
    assert result['completed_steps']==[1,2,3,4,5,6]
    assert page.locator('#payment-card-number').input_value()==''
    assert result['booking_confirmed'] is False
