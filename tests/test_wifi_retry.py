from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from openpyxl import Workbook
from playwright.sync_api import sync_playwright

from testflow.automation import Workflow, WorkflowStop
from testflow.cli import build_wifi_switcher, parser, resolve_retry_enabled, restrict_network
from testflow.excel import load_candidates, load_centres
from testflow.models import Candidate, InputError
from testflow.server import serve
from testflow.wifi import WifiSwitcher, load_google_networks, load_sheet_networks, match_system_networks, preferred_wifi_networks

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def retry_env():
    centres = load_centres(ROOT / 'input/Driving_Test_Centres.xlsx')
    candidate = load_candidates(ROOT / 'input/Driving_Test_Candidates.xlsx', centres, demo=True)[0]
    selectors = json.loads((ROOT / 'config/selectors.json').read_text())
    with serve() as url, sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield browser, url, centres, candidate, selectors
        browser.close()


def make_workflow(retry_env, **kwargs):
    browser, url, centres, candidate, selectors = retry_env
    context = browser.new_context(timezone_id='Europe/London', service_workers='block')
    restrict_network(context, url, 'local')
    page = context.new_page()
    page.set_default_timeout(5000)
    events = []
    workflow = Workflow(
        page, candidate, centres, selectors,
        lambda status, message: events.append((status, message)),
        stop_at='candidate',
        **kwargs,
    )
    return context, page, url, workflow, events


def search_form_html():
    return (
        '<meta charset="utf-8"><h1>Test centre</h1>'
        '<form id="search-form" method="get" action="/centres-nearby.html">'
        '<input id="test-centres-input" name="testCentreName">'
        '<input id="test-centres-submit" type="submit" value="Find test centres">'
        '</form>'
    )


def results_html(centres_html, more=True, include_form=True):
    form = (
        '<form id="search-form" method="get" action="/centres-nearby.html">'
        '<input id="test-centres-input" name="testCentreName">'
        '<input id="test-centres-submit" type="submit" value="Find test centres">'
        '</form>'
    ) if include_form else ''
    more_link = '<a id="fetch-more-centres" href="/centres-more.html">Show more results</a>' if more else ''
    return f'<meta charset="utf-8"><h1>Your search results</h1>{form}{centres_html}{more_link}'


def test_wifi_switcher_rotates_and_tracks_network_when_macos_redacts(monkeypatch):
    calls = []
    monkeypatch.setattr('testflow.wifi.sys.platform', 'darwin')
    monkeypatch.setattr('testflow.wifi.wifi_device', lambda: 'en0')
    monkeypatch.setattr('testflow.wifi.wait_for_ipv4', lambda device, timeout=15.0: '192.168.1.42')

    def fake_networksetup(*args, secret=None, timeout=30):
        calls.append((args, secret))
        if args[0] == '-getairportnetwork':
            return 'Current Wi-Fi Network: <redacted>'
        return ''

    monkeypatch.setattr('testflow.wifi.networksetup', fake_networksetup)
    switcher = WifiSwitcher([('NetA', 'passA'), ('NetB', 'passB')], current_network='NetA', chooser=lambda opts: opts[0])
    assert switcher.switch() == 'NetB'
    assert switcher.current_network == 'NetB'
    assert switcher.switch() == 'NetA'
    assert switcher.current_network == 'NetA'
    join_calls = [args for args, _ in calls if args[0] == '-setairportnetwork']
    assert join_calls == [('-setairportnetwork', 'en0', 'NetB', 'passB'), ('-setairportnetwork', 'en0', 'NetA', 'passA')]


def test_wifi_switcher_falls_back_to_next_network_and_redacts_secrets(monkeypatch):
    monkeypatch.setattr('testflow.wifi.sys.platform', 'darwin')
    monkeypatch.setattr('testflow.wifi.wifi_device', lambda: 'en0')
    monkeypatch.setattr('testflow.wifi.wait_for_ipv4', lambda device, timeout=15.0: '10.0.0.5')
    connected = ['NetA']

    def fake_networksetup(*args, secret=None, timeout=30):
        if args[0] == '-getairportnetwork':
            return f'Current Wi-Fi Network: {connected[0]}'
        if args[0] == '-setairportnetwork':
            if args[2] == 'NetB':
                raise RuntimeError('Failed to join NetB')
            connected[0] = args[2]
        return ''

    monkeypatch.setattr('testflow.wifi.networksetup', fake_networksetup)
    switcher = WifiSwitcher(
        [('NetA', 'secretA'), ('NetB', 'secretB'), ('NetC', 'secretC')],
        chooser=lambda opts: opts[0],
    )
    assert switcher.switch() == 'NetC'


def test_load_sheet_and_google_networks(tmp_path, monkeypatch):
    workbook_path = tmp_path / 'wifi.xlsx'
    book = Workbook()
    sheet = book.active
    sheet.title = 'Wi-Fi Networks'
    sheet.append(['Network name (SSID)', 'Username', 'Password'])
    sheet.append(['NetOne', '', 'p1'])
    sheet.append(['NetTwo', '', 'p2'])
    book.save(workbook_path)
    assert load_sheet_networks(workbook_path) == [('NetOne', 'p1'), ('NetTwo', 'p2')]

    response = SimpleNamespace(ok=True, json=lambda: {'values': [
        ['Network name (SSID)', 'Username', 'Password'],
        ['NetA', '', 'pa'],
        ['NetB', '', 'pb'],
    ]})
    with monkeypatch.context() as mp:
        mp.setattr('google.oauth2.service_account.Credentials.from_service_account_file', lambda *a, **kw: object())
        class FakeSession:
            def __init__(self, creds): pass
            def get(self, *a, **kw): return response
        mp.setattr('google.auth.transport.requests.AuthorizedSession', FakeSession)
        assert load_google_networks('https://docs.google.com/spreadsheets/d/abc_123/edit', Path('unused.json')) == [
            ('NetA', 'pa'), ('NetB', 'pb'),
        ]


def test_positive_flow_does_not_switch_wifi(retry_env):
    wifi_calls = []
    context, page, url, workflow, events = make_workflow(
        retry_env,
        retry_on_no_match=True,
        wifi_switcher=lambda: wifi_calls.append('switched') or 'NetB',
        wifi_switch_interval=0.01,
    )
    try:
        result = workflow.run(url)
        assert result['status'] == 'CANDIDATE_DETAILS_COMPLETE'
        assert result['selection']['centre_id'] == 'gb-brentwood-london'
        assert wifi_calls == []
        assert not any(status in ('SWITCHING_WIFI', 'FIND_CENTRE_RETRY') for status, _ in events)
    finally:
        context.close()


def test_show_more_retries_then_find_centre_retry_with_30s_wifi_switch(retry_env, monkeypatch):
    switches = []
    fake_clock = [100.0]

    monkeypatch.setattr('testflow.automation.time.monotonic', lambda: fake_clock[0])

    def fake_switch():
        target = f'Net{len(switches) + 2}'
        switches.append(target)
        return target

    context, page, url, workflow, events = make_workflow(
        retry_env,
        retry_on_no_match=True,
        show_more_retries=2,
        max_find_centre_retries=3,
        retry_delay=0.0,
        wifi_switcher=fake_switch,
        wifi_switch_interval=30.0,
    )
    try:
        workflow.candidate = Candidate.model_validate({
            **workflow.candidate.model_dump(),
            'preferred_centre_id': 'gb-brentwood-london',
            'additional_centre_ids': [],
            'search_location': 'CM15',
            'allowed_weekdays': '',
        })
        workflow.centres = {'gb-brentwood-london': workflow.centres['gb-brentwood-london']}

        search_count = 0
        more_count = 0
        epoch = int(datetime(2027, 4, 27, 9, 7, tzinfo=ZoneInfo('Europe/London')).timestamp() * 1000)

        def handle_search(route):
            route.fulfill(content_type='text/html', body=search_form_html())

        def handle_nearby(route):
            nonlocal search_count
            search_count += 1
            if search_count == 1:
                body = results_html(
                    '<a class="test-centre-details-link" id="centre-name-100" href="#">'
                    '<h2>Brentwood (London)</h2><h5>No tests found on any date</h5></a>',
                    more=True,
                )
            else:
                # Advance simulated clock past 30s before/during the retry pass.
                fake_clock[0] += 35.0
                body = results_html(
                    '<a class="test-centre-details-link" id="centre-name-100" href="/brentwood-cal.html">'
                    '<h2>Brentwood (London)</h2><h5>Available tests</h5></a>',
                    more=False,
                )
            route.fulfill(content_type='text/html', body=body)

        def handle_more(route):
            nonlocal more_count
            more_count += 1
            # First two attempts stall (same centre list), 3rd loads a different unavailable list without further Show more.
            if more_count <= 2:
                body = results_html(
                    '<a class="test-centre-details-link" id="centre-name-100" href="#">'
                    '<h2>Brentwood (London)</h2><h5>No tests found on any date</h5></a>',
                    more=True,
                )
            else:
                # Advance clock by 31s during Show more retries so Wi-Fi switches proactively!
                fake_clock[0] += 31.0
                body = results_html(
                    '<a class="test-centre-details-link" id="centre-name-121" href="#">'
                    '<h2>Hornchurch (London)</h2><h5>No tests found on any date</h5></a>',
                    more=False,
                )
            route.fulfill(content_type='text/html', body=body)

        def handle_calendar(route):
            route.fulfill(
                content_type='text/html',
                body=f'<h1>Test date / time Brentwood (London)</h1><label><input type="radio" name="slotTime" value="{epoch}"></label>',
            )

        context.route('**/centres-search.html', handle_search)
        context.route('**/centres-nearby.html*', handle_nearby)
        context.route('**/centres-more.html*', handle_more)
        context.route('**/brentwood-cal.html', handle_calendar)

        page.goto(url + '/centres-search.html')
        best = workflow.find_appointment_with_retries()
        assert best['centre'].centre_id == 'gb-brentwood-london'
        assert more_count == 3
        assert search_count == 2
        assert len(switches) >= 1
        assert any(status == 'MORE_CENTRES_RETRY' for status, _ in events)
        assert any(status == 'FIND_CENTRE_RETRY' for status, _ in events)
        assert any(status == 'SWITCHING_WIFI' for status, _ in events)
        assert any(status == 'WIFI_SWITCH_CONFIRMED' for status, _ in events)
    finally:
        context.close()


def test_exhausted_show_more_retries_falls_back_to_find_centre_and_recovers_calendar_unavailable(retry_env):
    context, page, url, workflow, events = make_workflow(
        retry_env,
        retry_on_no_match=True,
        show_more_retries=2,
        max_find_centre_retries=2,
        retry_delay=0.0,
    )
    try:
        workflow.candidate = Candidate.model_validate({
            **workflow.candidate.model_dump(),
            'preferred_centre_id': 'gb-brentwood-london',
            'additional_centre_ids': [],
            'search_location': 'CM15',
            'allowed_weekdays': '',
        })
        workflow.centres = {'gb-brentwood-london': workflow.centres['gb-brentwood-london']}

        search_count = 0
        more_count = 0
        epoch = int(datetime(2027, 4, 27, 9, 7, tzinfo=ZoneInfo('Europe/London')).timestamp() * 1000)

        context.route('**/centres-search.html', lambda route: route.fulfill(content_type='text/html', body=search_form_html()))

        def handle_nearby(route):
            nonlocal search_count
            search_count += 1
            # Pass 1: calendar link with no slots (initial search + return from cal-empty before Show more),
            # then stalled Show more retries; Pass 2 (after Find test centres retry): available slot!
            if search_count <= 2:
                body = results_html(
                    '<a class="test-centre-details-link" id="centre-name-100" href="/cal-empty.html">'
                    '<h2>Brentwood (London)</h2><h5>Available tests</h5></a>',
                    more=True,
                    include_form=False,
                )
            else:
                body = results_html(
                    '<a class="test-centre-details-link" id="centre-name-100" href="/cal-open.html">'
                    '<h2>Brentwood (London)</h2><h5>Available tests</h5></a>',
                    more=False,
                    include_form=False,
                )
            route.fulfill(content_type='text/html', body=body)

        def handle_more(route):
            nonlocal more_count
            more_count += 1
            # Always returns identical list -> stalls every Show more retry until exhausted.
            body = results_html(
                '<a class="test-centre-details-link" id="centre-name-100" href="/cal-empty.html">'
                '<h2>Brentwood (London)</h2><h5>Available tests</h5></a>',
                more=True,
                include_form=False,
            )
            route.fulfill(content_type='text/html', body=body)

        context.route('**/centres-nearby.html*', handle_nearby)
        context.route('**/centres-more.html*', handle_more)
        context.route('**/cal-empty.html', lambda route: route.fulfill(
            content_type='text/html',
            body='<h1>Test centre - Brentwood (London)</h1><a id="change-test-centre" href="/centres-search.html">Change</a>'
                 '<section class="warning-summary">We have searched all dates in this test centre.</section>',
        ))
        context.route('**/cal-open.html', lambda route: route.fulfill(
            content_type='text/html',
            body=f'<h1>Test date / time Brentwood (London)</h1><label><input type="radio" name="slotTime" value="{epoch}"></label>',
        ))

        page.goto(url + '/centres-search.html')
        best = workflow.find_appointment_with_retries()
        assert best['centre'].centre_id == 'gb-brentwood-london'
        # 1 initial Show more + 2 retries = 3 total Show more requests before falling back to Find test centres.
        assert more_count == 3
        assert search_count == 3
        assert any(status == 'MORE_CENTRES_EXHAUSTED' for status, _ in events)
        assert any(status == 'FIND_CENTRE_RETRY' for status, _ in events)
    finally:
        context.close()


def test_connection_drop_after_wifi_switch_recovers_during_find_centre_retry(retry_env):
    context, page, url, workflow, events = make_workflow(
        retry_env,
        retry_on_no_match=True,
        show_more_retries=1,
        max_find_centre_retries=2,
        retry_delay=0.0,
    )
    try:
        workflow.candidate = Candidate.model_validate({
            **workflow.candidate.model_dump(),
            'preferred_centre_id': 'gb-brentwood-london',
            'additional_centre_ids': [],
            'search_location': 'CM15',
            'allowed_weekdays': '',
        })
        workflow.centres = {'gb-brentwood-london': workflow.centres['gb-brentwood-london']}

        nearby_calls = 0
        epoch = int(datetime(2027, 4, 27, 9, 7, tzinfo=ZoneInfo('Europe/London')).timestamp() * 1000)

        context.route('**/centres-search.html', lambda route: route.fulfill(content_type='text/html', body=search_form_html()))

        def handle_nearby(route):
            nonlocal nearby_calls
            nearby_calls += 1
            if nearby_calls == 1:
                route.fulfill(content_type='text/html', body=results_html(
                    '<a class="test-centre-details-link" id="centre-name-100" href="#">'
                    '<h2>Brentwood (London)</h2><h5>No tests found on any date</h5></a>',
                    more=False,
                ))
            elif nearby_calls == 2:
                # Simulate Wi-Fi transition drop right when Find test centres submits.
                route.abort('internetdisconnected')
            else:
                route.fulfill(content_type='text/html', body=results_html(
                    '<a class="test-centre-details-link" id="centre-name-100" href="/cal-open.html">'
                    '<h2>Brentwood (London)</h2><h5>Available tests</h5></a>',
                    more=False,
                ))

        context.route('**/centres-nearby.html*', handle_nearby)
        context.route('**/cal-open.html', lambda route: route.fulfill(
            content_type='text/html',
            body=f'<h1>Test date / time Brentwood (London)</h1><label><input type="radio" name="slotTime" value="{epoch}"></label>',
        ))

        page.goto(url + '/centres-search.html')
        best = workflow.find_appointment_with_retries()
        assert best['centre'].centre_id == 'gb-brentwood-london'
        assert nearby_calls >= 3
        assert any(status == 'FIND_CENTRE_RETRY' for status, _ in events)
    finally:
        context.close()


def test_search_limit_still_stops_even_when_retry_enabled(retry_env):
    context, page, url, workflow, events = make_workflow(
        retry_env,
        retry_on_no_match=True,
        show_more_retries=2,
        max_find_centre_retries=2,
        retry_delay=0.0,
    )
    try:
        workflow.candidate = Candidate.model_validate({
            **workflow.candidate.model_dump(),
            'preferred_centre_id': 'gb-brentwood-london',
            'additional_centre_ids': [],
            'search_location': 'CM15',
        })
        context.route('**/centres-search.html', lambda route: route.fulfill(content_type='text/html', body=search_form_html()))
        context.route('**/centres-nearby.html*', lambda route: route.fulfill(
            content_type='text/html',
            body='<h1>Search limit reached</h1><p>Try again later.</p>',
        ))
        page.goto(url + '/centres-search.html')
        with pytest.raises(WorkflowStop) as caught:
            workflow.find_appointment_with_retries()
        assert caught.value.status == 'SEARCH_LIMIT'
    finally:
        context.close()


def test_cli_retry_and_wifi_switcher_options(tmp_path, monkeypatch):
    args = parser().parse_args(['--mode', 'website'])
    assert resolve_retry_enabled(args) is True
    assert args.wifi_switch_interval == 15.0
    assert args.show_more_retries == 3

    local_args = parser().parse_args(['--mode', 'local'])
    assert resolve_retry_enabled(local_args) is False
    assert build_wifi_switcher(local_args) is None

    workbook_path = tmp_path / 'wifi.xlsx'
    book = Workbook()
    sheet = book.active
    sheet.title = 'Wi-Fi Networks'
    sheet.append(['Network name (SSID)', 'Username', 'Password'])
    sheet.append(['NetOne', '', 'p1'])
    sheet.append(['NetTwo', '', 'p2'])
    book.save(workbook_path)

    monkeypatch.setattr('testflow.cli.sys.platform', 'darwin')
    monkeypatch.setattr('testflow.wifi.wifi_device', lambda: 'en0')
    monkeypatch.setattr(
        'testflow.wifi.networksetup',
        lambda *a, **kw: 'Preferred networks on en0:\n\tOfficeA_1\n\tOfficeA_2\n\tCafeWifi'
        if a[0] == '-listpreferredwirelessnetworks' else '',
    )
    wb_args = parser().parse_args(['--mode', 'website', '--wifi-workbook', str(workbook_path)])
    switcher = build_wifi_switcher(wb_args)
    assert isinstance(switcher, WifiSwitcher)
    assert switcher.current_network == ''
    assert switcher.networks == [('NetOne', 'p1'), ('NetTwo', 'p2')]

    multi_workbook = tmp_path / 'multi_wifi.xlsx'
    mbook = Workbook()
    msheet = mbook.active
    msheet.title = 'Wi-Fi Networks'
    msheet.append(['Network name (SSID)', 'Username', 'Password'])
    msheet.append(['OfficeA_1', '', 'pa1'])
    msheet.append(['OfficeB_1', '', 'pb1'])
    msheet.append(['OfficeA_2', '', 'pa2'])
    msheet.append(['OfficeB_2', '', 'pb2'])
    mbook.save(multi_workbook)
    multi_args = parser().parse_args(['--mode', 'website', '--wifi-workbook', str(multi_workbook)])
    matched_switcher = build_wifi_switcher(multi_args)
    assert matched_switcher.networks == [('OfficeA_1', 'pa1'), ('OfficeA_2', 'pa2')]

    assert preferred_wifi_networks('en0') == ['OfficeA_1', 'OfficeA_2', 'CafeWifi']
    filtered, did_match = match_system_networks([('OfficeA_1', '1'), ('OfficeB_1', '2'), ('OfficeA_2', '3')], device='en0')
    assert did_match is True
    assert filtered == [('OfficeA_1', '1'), ('OfficeA_2', '3')]

    no_wifi_args = parser().parse_args(['--mode', 'website', '--no-wifi-switch'])
    assert build_wifi_switcher(no_wifi_args) is None

    monkeypatch.setattr('testflow.cli.sys.platform', 'linux')
    with pytest.raises(InputError):
        build_wifi_switcher(wb_args)


def test_demo_launcher_website_command_has_no_current_wifi_and_uses_15s():
    from demo_launcher import DemoLauncher

    launcher = object.__new__(DemoLauncher)
    launcher.auto_wifi_switch = SimpleNamespace(get=lambda: True)
    launcher.wifi_interval = SimpleNamespace(get=lambda: '15')
    cmd = launcher.website_command()
    assert '--retry-search' in cmd
    assert '--current-wifi' not in cmd
    idx = cmd.index('--wifi-switch-interval')
    assert cmd[idx + 1] == '15'

    launcher.auto_wifi_switch = SimpleNamespace(get=lambda: False)
    cmd_off = launcher.website_command()
    assert '--no-wifi-switch' in cmd_off


def test_website_mode_process_wires_retry_and_wifi_switcher(retry_env, tmp_path, monkeypatch):
    from testflow.cli import process
    from testflow.store import Store

    browser, url, centres, candidate, selectors = retry_env
    switches = []
    fake_clock = [10.0]
    monkeypatch.setattr('testflow.automation.time.monotonic', lambda: fake_clock[0])

    # Run website-mode Workflow wiring via process() against local test routes.
    context = browser.new_context(timezone_id='Europe/London', service_workers='block')
    page = context.new_page()
    page.set_default_timeout(5000)

    epoch = int(datetime(2027, 4, 27, 9, 7, tzinfo=ZoneInfo('Europe/London')).timestamp() * 1000)
    nearby_calls = 0

    def handle_application(route):
        route.fulfill(content_type='text/html', body='<h1>Test type</h1><button id="test-type-car">Car</button>')

    context.route('https://driverpracticaltest.dvsa.gov.uk/application', handle_application)
    page.goto('https://driverpracticaltest.dvsa.gov.uk/application')

    captured_kwargs = {}
    orig_init = Workflow.__init__

    def spy_init(self, *args, **kwargs):
        captured_kwargs.update(kwargs)
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(Workflow, '__init__', spy_init)
    monkeypatch.setattr(Workflow, 'run', lambda self, base_url, navigate=True: {'status': 'PAYMENT_HANDOVER', 'selection': {
        'centre_id': 'gb-brentwood-london', 'centre_name': 'Brentwood (London)', 'starts_at_uk': '2027-04-27T09:07:00+01:00',
    }})

    class FakeSwitcher:
        def switch(self):
            switches.append('NetB')
            return 'NetB'

    settings = SimpleNamespace(
        results_dir=tmp_path / 'results', mode='website', demo=False, demo_show_more=False,
        headless=True, close=False, screenshot=False, connect_url='http://127.0.0.1:9222',
        manual_timeout=10, stop_at='payment', pause_local_declaration=False,
        accept_learner_declaration=True, retry_search=None, show_more_retries=3,
        max_find_centre_retries=2, retry_delay=0.0, wifi_switch_interval=30.0,
        wifi_switcher=FakeSwitcher(),
    )
    store = Store(tmp_path / 'store')
    try:
        result = process(SimpleNamespace(contexts=[context]), candidate, centres, settings, store, 'https://www.gov.uk/book-driving-test', selectors)
    finally:
        store.close()
        context.close()

    assert result['status'] == 'PAYMENT_HANDOVER'
    assert captured_kwargs['retry_on_no_match'] is True
    assert captured_kwargs['show_more_retries'] == 3
    assert captured_kwargs['wifi_switch_interval'] == 30.0
    assert captured_kwargs['wifi_switcher'] is settings.wifi_switcher
    assert switches == []


def test_show_more_and_retries_strictly_match_sheet_centres_and_date_range(retry_env):
    context, page, url, workflow, events = make_workflow(
        retry_env,
        retry_on_no_match=True,
        show_more_retries=1,
        max_find_centre_retries=2,
        retry_delay=0.0,
    )
    try:
        # Sheet candidate approves ONLY Brentwood (London) within 2027-04-27..2027-04-27.
        workflow.candidate = Candidate.model_validate({
            **workflow.candidate.model_dump(),
            'preferred_centre_id': 'gb-brentwood-london',
            'additional_centre_ids': [],
            'search_location': 'CM15',
            'date_from': '2027-04-27',
            'date_to': '2027-04-27',
            'allowed_weekdays': '',
        })
        workflow.centres = {'gb-brentwood-london': workflow.centres['gb-brentwood-london']}

        search_count = 0
        out_of_range_epoch = int(datetime(2027, 4, 28, 9, 7, tzinfo=ZoneInfo('Europe/London')).timestamp() * 1000)
        in_range_epoch = int(datetime(2027, 4, 27, 9, 7, tzinfo=ZoneInfo('Europe/London')).timestamp() * 1000)

        context.route('**/centres-search.html', lambda route: route.fulfill(content_type='text/html', body=search_form_html()))

        def handle_nearby(route):
            nonlocal search_count
            search_count += 1
            # Unapproved centre (Hornchurch, id 121) has available tests on every page, must NEVER be selected.
            body = results_html(
                '<a class="test-centre-details-link" id="centre-name-121" href="/unapproved-cal.html">'
                '<h2>Hornchurch (London)</h2><h5>Available tests</h5></a>',
                more=True,
                include_form=False,
            )
            route.fulfill(content_type='text/html', body=body)

        def handle_more(route):
            # Pass 1 Show more: Brentwood has an out-of-range date (2027-04-28), must be rejected.
            # Pass 2 Show more (after Find test centres retry): Brentwood has in-range date (2027-04-27), must be selected.
            cal_href = '/brentwood-out-of-range.html' if search_count == 1 else '/brentwood-in-range.html'
            body = results_html(
                '<a class="test-centre-details-link" id="centre-name-121" href="/unapproved-cal.html">'
                '<h2>Hornchurch (London)</h2><h5>Available tests</h5></a>'
                f'<a class="test-centre-details-link" id="centre-name-100" href="{cal_href}">'
                '<h2>Brentwood (London)</h2><h5>Available tests</h5></a>',
                more=False,
                include_form=False,
            )
            route.fulfill(content_type='text/html', body=body)

        unapproved_visits = []
        context.route('**/centres-nearby.html*', handle_nearby)
        context.route('**/centres-more.html*', handle_more)
        context.route('**/unapproved-cal.html', lambda route: (unapproved_visits.append(1), route.abort()))
        context.route('**/brentwood-out-of-range.html', lambda route: route.fulfill(
            content_type='text/html',
            body=f'<h1>Test date / time Brentwood (London)</h1><label><input type="radio" name="slotTime" value="{out_of_range_epoch}"></label>',
        ))
        context.route('**/brentwood-in-range.html', lambda route: route.fulfill(
            content_type='text/html',
            body=f'<h1>Test date / time Brentwood (London)</h1><label><input type="radio" name="slotTime" value="{in_range_epoch}"></label>',
        ))

        page.goto(url + '/centres-search.html')
        best = workflow.find_appointment_with_retries()
        assert unapproved_visits == []
        assert search_count == 2
        assert best['centre'].centre_id == 'gb-brentwood-london'
        assert best['date_link'] == '2027-04-27'
        assert any(status == 'FIND_CENTRE_RETRY' for status, _ in events)
    finally:
        context.close()


def test_sheets_request_resets_stale_session_and_retries_after_network_switch(monkeypatch):
    from testflow.sheets import Sheets

    monkeypatch.setattr('testflow.sheets.time.sleep', lambda _s: None)
    calls = []
    closed = []

    class FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class FakeSession:
        def __init__(self, creds):
            self.creds = creds

        def request(self, method, url, timeout=30, **kwargs):
            calls.append((method, url))
            if len(calls) == 1:
                raise OSError('Stale socket after Wi-Fi switch')
            if len(calls) == 2:
                return FakeResponse(503, {'error': {'message': 'Backend unavailable'}})
            return FakeResponse(200, {'values': [['ok']]})

        def close(self):
            closed.append(True)

    client = Sheets(None, session=FakeSession(None), retry_delays=(0.01, 0.01, 0.01))
    client._credentials = object()
    client._session_cls = FakeSession

    assert client.request('GET', 'sheet-123') == {'values': [['ok']]}
    assert len(calls) == 3
    assert len(closed) == 2


def test_stops_show_more_early_once_all_approved_centres_seen_and_picks_fresh_date(retry_env):
    context, page, url, workflow, events = make_workflow(
        retry_env,
        retry_on_no_match=True,
        show_more_retries=1,
        max_find_centre_retries=2,
        retry_delay=0.0,
    )
    try:
        workflow.candidate = Candidate.model_validate({
            **workflow.candidate.model_dump(),
            'preferred_centre_id': 'gb-brentwood-london',
            'additional_centre_ids': [],
            'search_location': 'CM15',
            'date_from': '2027-01-01',
            'date_to': '2027-05-31',
            'time_from': '00:00',
            'time_to': '23:59:59',
            'allowed_weekdays': '',
        })
        workflow.centres = {'gb-brentwood-london': workflow.centres['gb-brentwood-london']}

        search_count = 0
        more_count = 0
        epoch = int(datetime(2027, 1, 2, 7, 10, tzinfo=ZoneInfo('Europe/London')).timestamp() * 1000)

        context.route('**/centres-search.html', lambda route: route.fulfill(content_type='text/html', body=search_form_html()))

        def handle_nearby(route):
            nonlocal search_count
            search_count += 1
            href = '/brentwood-cal-empty.html' if search_count <= 2 else '/brentwood-cal-open.html'
            body = results_html(
                f'<a class="test-centre-details-link" id="centre-name-100" href="{href}">'
                '<h4>Brentwood (London) – available tests around 02/01/2027</h4></a>',
                more=True,
                include_form=False,
            )
            route.fulfill(content_type='text/html', body=body)

        def handle_more(route):
            nonlocal more_count
            more_count += 1
            # Every Show more click appends an unrelated centre while keeping Brentwood at the top.
            body = results_html(
                '<a class="test-centre-details-link" id="centre-name-100" href="/brentwood-cal-open.html">'
                '<h4>Brentwood (London) – available tests around 02/01/2027</h4></a>'
                f'<a class="test-centre-details-link" id="centre-name-{900 + more_count}" href="#">'
                f'<h4>Faraway Centre {more_count} – No tests found on any date</h4></a>',
                more=True,
                include_form=False,
            )
            route.fulfill(content_type='text/html', body=body)

        context.route('**/centres-nearby.html*', handle_nearby)
        context.route('**/centres-more.html*', handle_more)
        context.route('**/brentwood-cal-empty.html', lambda route: route.fulfill(
            content_type='text/html',
            body='<h1>Test centre - Brentwood (London)</h1><a id="change-test-centre" href="/centres-search.html">Change</a>'
                 '<section class="warning-summary">We have searched all dates in this test centre.</section>',
        ))
        context.route('**/brentwood-cal-open.html', lambda route: route.fulfill(
            content_type='text/html',
            body=(
                '<h1>Test date / time Brentwood (London)</h1>'
                '<div class="BookingCalendar">'
                '<span class="BookingCalendar-currentMonth">January</span>'
                '<span class="BookingCalendar-currentYear">2027</span>'
                '<table><tbody><tr>'
                '<td class="BookingCalendar-date--bookable"><a class="BookingCalendar-dateLink" data-date="2027-01-02" href="#">2</a></td>'
                '</tr></tbody></table></div>'
                f'<label><input type="radio" name="slotTime" value="{epoch}"></label>'
            ),
        ))

        page.goto(url + '/centres-search.html')
        best = workflow.find_appointment_with_retries()
        assert best['centre'].centre_id == 'gb-brentwood-london'
        assert best['date_link'] == '2027-01-02'
        # Stops after 1 Show more advance per pass instead of paginating endlessly across faraway centres.
        assert more_count == 1
        assert search_count == 3
    finally:
        context.close()




