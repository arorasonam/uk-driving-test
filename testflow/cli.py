import argparse
from contextlib import ExitStack
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, Error as PlaywrightError, TimeoutError as PlaywrightTimeout
from .automation import Workflow, WorkflowStop
from .excel import load_candidates, load_centres
from .models import InputError
from .server import serve, ROOT
from .store import BusyLicence, Store
from .sources import download_sheet
from .sheets import Sheets
from .queue import StatusQueue, LocalTable, centre_records, run_queue, safe_error
from .proxy import LocalProxyBridge, ProxyRotator, load_proxy_config
from .telegram import load_notifier
from .timing import NavigationTimer
from .wifi import (
    DEFAULT_WIFI_SHEET_URL,
    WifiSwitcher,
    load_google_networks,
    load_sheet_networks,
    match_system_networks,
)

WIFI_SWITCH_SCRIPT = ROOT.parent / 'wifi-switch-test' / 'wifi_switch.py'


def parser():
    p = argparse.ArgumentParser(description='Excel-driven saved-page booking workflow. Stops before payment processing.')
    p.add_argument('--mode', choices=['local', 'website'], default='local')
    p.add_argument('--base-url', help='Local test entry URL, or official GOV.UK/DVSA HTTPS entry in website mode.')
    p.add_argument('--centres', type=Path, default=ROOT / 'input' / 'Driving_Test_Centres.xlsx')
    p.add_argument('--candidates', type=Path, default=ROOT / 'input' / 'Driving_Test_Candidates.xlsx')
    p.add_argument('--input-source', choices=['local', 'google'], default='local', help='Read local workbooks (default) or use authenticated Google Sheets with status updates.')
    p.add_argument('--one-candidate', action='store_true', help='Process at most one Pending candidate row.')
    p.add_argument('--sheets-config', type=Path, default=ROOT / 'config' / 'google_sheets.json')
    p.add_argument('--telegram-config', type=Path, default=ROOT / 'config' / 'telegram.json', help='Private Telegram JSON configuration; absent/disabled means no notification.')
    p.add_argument('--centres-url', help='Override the Google Sheets centres sharing link.')
    p.add_argument('--candidates-url', help='Override the Google Sheets candidates sharing link.')
    p.add_argument('--validate-only', action='store_true', help='Read and validate inputs, then exit without starting a browser or booking session.')
    p.add_argument('--google-credentials', type=Path, default=ROOT / 'config' / 'service-account.json')
    p.add_argument('--prepare-queue', action='store_true', help='Add Status/Error and default blank candidate statuses to Pending; no browser starts.')
    p.add_argument('--demo', action='store_true', help='Use a fictional in-memory profile and the one captured Brentwood appointment. Local mode only.')
    p.add_argument('--demo-show-more', action='store_true', help='Run the built-in four-page local demo with one simulated disconnect.')
    p.add_argument('--pause-for-wifi', action='store_true', help='Pause the Show more demo on list 2 so you can switch Wi-Fi before continuing.')
    p.add_argument('--demo-wifi-network', metavar='SSID', help='Automatically join this saved macOS network on list 2 of the local Show more demo.')
    p.add_argument('--headless', action='store_true', help='Headless local testing only.')
    p.add_argument('--close', action='store_true', help='Close the browser automatically after each run.')
    p.add_argument('--stop-at', choices=['candidate', 'payment'], default='payment',
                   help='Stop on the payment page (default), or before candidate submission with candidate.')
    p.add_argument('--channel', choices=['chromium', 'chrome', 'msedge'], default='chromium')
    p.add_argument('--connect-url', help='Attach to a loopback Chrome debugging endpoint, e.g. http://127.0.0.1:9222.')
    p.add_argument('--accept-learner-declaration', action='store_true',
                   help='Learner self-service only: confirm you are the candidate in the first Pending row and authorise its declaration. Later candidates require manual confirmation.')
    p.add_argument('--manual-timeout', type=int, default=180, help='Seconds to wait for a learner declaration, CAPTCHA or queue (1–1800).')
    p.add_argument('--pause-local-declaration', action='store_true', help='Exercise manual intervention on the fictional declaration.')
    p.add_argument('--screenshot', action='store_true', help='Save a local screenshot; it can contain candidate personal data.')
    p.add_argument('--data-dir', type=Path, default=ROOT / 'data')
    p.add_argument('--results-dir', type=Path, default=ROOT / 'results')
    p.add_argument('--serve-only', action='store_true', help='Open no browser; serve sanitized HTML for manual inspection.')
    p.add_argument('--port', type=int, default=8765, help='Port for --serve-only (127.0.0.1 only).')
    p.add_argument('--dashboard', action='store_true', help='Run the local operator-led preparation dashboard; no browser automation is started.')
    p.add_argument('--dashboard-port', type=int, default=8001, help='Loopback port for --dashboard (default: 8001).')
    p.add_argument('--open-dashboard', action='store_true', help='Open the local preparation dashboard in the default browser.')
    p.add_argument('--unlock', metavar='RUN_ID', help='Clear a stale LOCAL lock only after its browser has been closed.')
    p.add_argument('--retry-search', action='store_true', default=None,
                   help='Retry Show more results and Find test centres when no dates are available (default in website mode).')
    p.add_argument('--no-retry-search', action='store_false', dest='retry_search',
                   help='Stop after the first pass when no dates are available.')
    p.add_argument('--show-more-retries', type=int, default=3,
                   help='Retries for Show more results per search pass when pagination stalls (default: 3).')
    p.add_argument('--max-find-centre-retries', type=int, default=0,
                   help='Maximum Find test centres retries when no dates are available (0 = unlimited).')
    p.add_argument('--retry-delay', type=float, default=1.0,
                   help='Seconds to wait between retries (default: 1.0).')
    p.add_argument('--wifi-switch-interval', type=float, default=15.0,
                   help='Seconds between automatic Wi-Fi switches during retries (default: 15).')
    p.add_argument('--wifi-sheet-url', help='Google Sheets URL containing the Networks tab for automatic Wi-Fi switching.')
    p.add_argument('--wifi-workbook', type=Path, help='Local .xlsx workbook containing a Wi-Fi Networks sheet.')
    p.add_argument('--current-wifi', help='Current macOS Wi-Fi network name (optional if macOS reports it).')
    p.add_argument('--no-wifi-switch', action='store_true',
                   help='Disable automatic periodic IP switching during search retries.')
    p.add_argument('--ip-mode', choices=['auto', 'wifi', 'proxy', 'none'], default='auto',
                   help='IP rotation mode on search retries: auto, wifi, proxy, or none (default: auto).')
    p.add_argument('--proxy-config', type=Path,
                   help='Path to UK proxy JSON config (defaults to config/proxy.json when enabled).')
    p.add_argument('--proxy-control-url',
                   help='Internal loopback control endpoint for an already-running local proxy bridge.')
    return p


def validate_url(url, mode):
    parsed = urlsplit(url)
    if parsed.username or parsed.password or parsed.fragment:
        raise InputError('Entry URL must not include credentials or fragments')
    if mode == 'local':
        if parsed.scheme != 'http' or parsed.hostname not in ['127.0.0.1', 'localhost', '::1']:
            raise InputError('Local mode accepts loopback HTTP URLs only')
    elif parsed.scheme != 'https' or parsed.hostname not in ['www.gov.uk', 'driverpracticaltest.dvsa.gov.uk'] or parsed.port not in [None, 443]:
        raise InputError('Website mode requires the exact official HTTPS entry host')
    return parsed


def validate_connect_url(url):
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise InputError('Invalid --connect-url port or address') from None
    if (parsed.scheme != 'http' or parsed.hostname not in ['127.0.0.1', 'localhost', '::1']
            or parsed.username or parsed.password or parsed.path not in ['', '/']
            or parsed.query or parsed.fragment or port is None or port == 0):
        raise InputError('--connect-url requires a loopback HTTP endpoint with a port, e.g. http://127.0.0.1:9222')


def attached_page(browser):
    pages = [page for context in browser.contexts for page in context.pages
             if not page.is_closed() and urlsplit(page.url).hostname == 'driverpracticaltest.dvsa.gov.uk']
    if len(pages) != 1:
        raise WorkflowStop('ATTACH_ERROR', 'Keep exactly one DVSA application tab open in the debugging-enabled Chrome window. No tab was opened or navigated.')
    page = pages[0]
    parsed = validate_url(page.url, 'website')
    if parsed.path != '/application':
        raise WorkflowStop('ATTACH_ERROR', 'Open the DVSA application test-type page manually before attaching. No navigation performed.')
    return page


def restrict_network(context, url, mode, cleanup=None):
    origin = urlsplit(url)
    counter = {'blocked': 0}

    def route(request_route):
        request = request_route.request
        parsed = urlsplit(request.url)
        if mode == 'local':
            allowed = (parsed.scheme, parsed.hostname, parsed.port) == (origin.scheme, origin.hostname, origin.port)
        else:
            # Let the service's resources/challenge frames operate normally. Restrict top-level navigation.
            main_navigation = request.is_navigation_request() and request.frame.parent_frame is None
            allowed = not main_navigation or (parsed.scheme == 'https' and parsed.hostname in ['www.gov.uk', 'driverpracticaltest.dvsa.gov.uk'])
        if allowed:
            request_route.continue_()
        else:
            counter['blocked'] += 1
            request_route.abort('blockedbyclient')

    context.route('**/*', route)
    if cleanup is not None:
        cleanup.append(lambda: context.unroute('**/*', route))
    if mode == 'local':
        context.route_web_socket('**/*', lambda socket: socket.close())
    return counter


def switch_demo_wifi(network):
    command = [sys.executable, str(WIFI_SWITCH_SCRIPT), '--connect', network]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return 'The Wi-Fi helper could not finish. Check the connection in the macOS Wi-Fi menu.'
    if result.returncode != 0:
        return 'macOS did not confirm the switch. Check that the target is saved and connected in the Wi-Fi menu.'
    return None


def handle_demo_wifi_pause(page, emit, timeout, network):
    pause = page.locator('#fixture-wifi-pause')
    failure = None
    if network:
        pause.evaluate('(dialog, network) => dialog.openWifiPause(network)', network)
        emit('SWITCHING_WIFI', 'Requesting the selected Wi-Fi network through macOS.')
        failure = switch_demo_wifi(network)
        if failure is None:
            emit('WIFI_SWITCH_CONFIRMED', 'macOS confirmed the selected Wi-Fi network. Refreshing centre list 2.')
            page.reload(wait_until='domcontentloaded')
            return
        emit('WIFI_SWITCH_UNCONFIRMED', failure)

    pause.evaluate('(dialog, message) => dialog.openWifiPause(null, message)', failure)
    emit('WAITING_FOR_WIFI_SWITCH', 'Switch Wi-Fi in the system menu, then click Continue after Wi-Fi switch in Chrome.')
    try:
        page.locator('#fixture-wifi-pause[open]:not([data-confirmed])').wait_for(state='detached', timeout=timeout * 1000)
    except PlaywrightTimeout:
        raise WorkflowStop('USER_ACTION_REQUIRED', 'The local Wi-Fi pause expired. Start the demo again to retry.') from None
    if pause.get_attribute('data-confirmed') is None:
        raise WorkflowStop('CANCELLED', 'The local Wi-Fi switch pause was cancelled.')
    pause.evaluate('(dialog) => dialog.close()')


def resolve_retry_enabled(settings):
    retry = getattr(settings, 'retry_search', None)
    if retry is not None:
        return bool(retry)
    return getattr(settings, 'mode', 'local') == 'website' and not getattr(settings, 'demo', False)


def build_wifi_switcher(args):
    explicit = bool(args.wifi_sheet_url or args.wifi_workbook or args.current_wifi)
    if args.no_wifi_switch or args.demo or args.demo_show_more:
        return None
    if not resolve_retry_enabled(args):
        return None
    if sys.platform != 'darwin':
        if explicit:
            raise InputError('Automatic Wi-Fi switching requires macOS.')
        return None
    try:
        if args.wifi_workbook:
            networks = load_sheet_networks(args.wifi_workbook)
        else:
            sheet_url = args.wifi_sheet_url
            if not sheet_url:
                try:
                    config = json.loads(args.sheets_config.read_text(encoding='utf-8'))
                    sheet_url = config.get('candidates_url') if isinstance(config, dict) else None
                except (OSError, ValueError):
                    sheet_url = None
            sheet_url = sheet_url or DEFAULT_WIFI_SHEET_URL
            networks = load_google_networks(sheet_url, args.google_credentials)
        networks, matched_system = match_system_networks(networks)
        if matched_system:
            names = ', '.join(name for name, _ in networks)
            print(f'Wi-Fi auto-switch matched {len(networks)} sheet network(s) on this Mac: {names}', flush=True)
        return WifiSwitcher(networks, current_network=args.current_wifi or '', report_ip=True)
    except RuntimeError as error:
        if explicit:
            raise InputError(str(error)) from None
        print(f'Wi-Fi auto-switch disabled: {error}', flush=True)
        return None


def build_ip_rotator(args, stack=None):
    ip_mode = getattr(args, 'ip_mode', 'auto')
    if ip_mode == 'none' or args.no_wifi_switch or args.demo or args.demo_show_more:
        return None, None
    if not resolve_retry_enabled(args):
        return None, None
    proxy_control_url = getattr(args, 'proxy_control_url', None)
    if proxy_control_url:
        validate_connect_url(proxy_control_url.rsplit('/', 1)[0] if proxy_control_url.endswith('/rotate') else proxy_control_url)
        token = os.environ.get('DRIVING_TEST_PROXY_TOKEN', '')
        return ProxyRotator(control_url=proxy_control_url, control_token=token), None

    proxy_arg = getattr(args, 'proxy_config', None)
    default_proxy_path = ROOT / 'config' / 'proxy.json'
    proxy_path = proxy_arg or default_proxy_path
    use_proxy = ip_mode == 'proxy' or proxy_arg is not None
    if not use_proxy and ip_mode == 'auto' and default_proxy_path.is_file():
        try:
            cfg = load_proxy_config(default_proxy_path)
            use_proxy = cfg.enabled
        except RuntimeError as error:
            print(f'Proxy auto-config skipped: {error}', flush=True)

    if use_proxy:
        if not proxy_path.is_file():
            raise InputError(f'Proxy config not found: {proxy_path}')
        try:
            config = load_proxy_config(proxy_path)
        except RuntimeError as error:
            raise InputError(str(error)) from None
        if not config.enabled and ip_mode == 'proxy' and proxy_arg is None:
            raise InputError('Proxy mode selected, but enabled is false in config/proxy.json.')
        if not args.connect_url:
            bridge = LocalProxyBridge(config).start()
            if stack is not None:
                stack.callback(bridge.stop)
            return ProxyRotator(bridge=bridge), bridge
        return ProxyRotator(config=config), None

    return build_wifi_switcher(args), None


def process(browser, candidate, centres, settings, store, base_url, selectors, run_id=None, on_handover=None):
    owns_lock=run_id is None
    run_id = run_id or store.acquire(candidate)
    directory = settings.results_dir.resolve() / run_id
    directory.mkdir(parents=True, exist_ok=True)
    result = {'run_id': run_id, 'candidate_id': candidate.candidate_id, 'mode': settings.mode,
              'demo': settings.demo, 'started_at_utc': datetime.now(timezone.utc).isoformat(),
              'status': 'OPENING', 'completed_steps': [], 'booking_confirmed': False, 'payment_submitted': False}
    context = None
    page = None
    attached = bool(getattr(settings, 'connect_url', None))
    show_more_demo = settings.mode == 'local' and getattr(settings, 'demo_show_more', False)
    demo_wifi_network = getattr(settings, 'demo_wifi_network', None) if show_more_demo else None
    pause_for_wifi = show_more_demo and (bool(demo_wifi_network) or getattr(settings, 'pause_for_wifi', False))
    cleanup = []

    def emit(status, message):
        result['status'] = status
        store.event(run_id, status, message)
        print(f'[{candidate.candidate_id}] {status}: {message}', flush=True)
        if pause_for_wifi and status == 'MORE_CENTRES' and page.url == f'{base_url}/centres-more.html?batch=2':
            handle_demo_wifi_pause(page, emit, settings.manual_timeout, demo_wifi_network)

    try:
        if attached:
            page = attached_page(browser)
            # Route only this tab; do not change unrelated tabs or create a fresh context.
            network = restrict_network(page, page.url, settings.mode, cleanup)
        else:
            context = browser.new_context(viewport={'width':1280,'height':900}, timezone_id='Europe/London',
                                          service_workers='block', accept_downloads=False)
            network = restrict_network(context, base_url, settings.mode)
            page = context.new_page()
            if show_more_demo:
                page.add_init_script(f'window.localShowMoreDemo = true; window.localShowMorePause = {json.dumps(pause_for_wifi)};')
                page.route(f'{base_url}/centres-more.html?batch=3', lambda route: route.abort('internetdisconnected'), times=1)
        page.set_default_timeout(60000)
        page.set_default_navigation_timeout(90000)
        retry_on_no_match = resolve_retry_enabled(settings)
        raw_max_retries = getattr(settings, 'max_find_centre_retries', 0)
        max_find_centre_retries = None if not raw_max_retries or raw_max_retries <= 0 else int(raw_max_retries)
        worker = Workflow(page, candidate, centres, selectors, emit, mode=settings.mode,
                          manual_timeout=settings.manual_timeout, stop_at=settings.stop_at,
                          pause_local=settings.pause_local_declaration,
                          accept_learner_declaration=getattr(settings, 'accept_learner_declaration', False),
                          retry_on_no_match=retry_on_no_match,
                          show_more_retries=getattr(settings, 'show_more_retries', 3),
                          max_find_centre_retries=max_find_centre_retries,
                          retry_delay=getattr(settings, 'retry_delay', 1.0),
                          wifi_switcher=getattr(settings, 'wifi_switcher', None) if retry_on_no_match else None,
                          wifi_switch_interval=getattr(settings, 'wifi_switch_interval', 15.0))
        timer = NavigationTimer(page, emit)
        timer.attach()
        try:
            result.update(worker.run(base_url, navigate=not attached))
        finally:
            timer.close()
            result['completed_steps'] = worker.completed
            if worker.selection:
                result['selection'] = worker.selection
        result['blocked_external_requests'] = network['blocked']
        if on_handover is not None:
            # Send and persist handover before any operator prompt or browser close.
            on_handover(result)
        if settings.screenshot:
            page.screenshot(path=str(directory / 'page-private.png'), full_page=True)
            result['private_screenshot_saved'] = True
        selection = result.get('selection', {})
        print('\a' + f'[{candidate.candidate_id}] {result["status"]}: {selection.get("centre_name", "")} {selection.get("starts_at_uk", "")}. NOT a confirmed booking.', flush=True)
        if not attached and not settings.headless and not settings.close:
            print('The same browser session remains open. The script will not enter payment details.', flush=True)
            try:
                input('Press Enter in this terminal to close this candidate browser and release its local lock: ')
            except EOFError:
                pass
    except WorkflowStop as error:
        result['error']=str(error)
        emit(error.status, str(error))
    except PlaywrightError as error:
        # Playwright exception strings can contain filled values, page URLs and DOM fragments.
        result['error']=safe_error(error,candidate)
        emit('PAGE_ERROR', result['error'])
    except KeyboardInterrupt:
        result['error']='The operator interrupted the run.'
        emit('CANCELLED', 'The operator interrupted the run.')
        raise
    except Exception as error:
        result['error']=safe_error(error,candidate)
        emit('FAILED', result['error'])
    finally:
        for remove_route in cleanup:
            try:
                remove_route()
            except PlaywrightError:
                pass
        if settings.screenshot and page and not page.is_closed() and not result.get('private_screenshot_saved'):
            try:
                page.screenshot(path=str(directory / 'page-private.png'), full_page=True, timeout=5000)
                result['private_screenshot_saved'] = True
            except PlaywrightError:
                result['screenshot_failed'] = True
        if context:
            try:
                context.close()
            except PlaywrightError:
                pass
        result['browser_closed'] = not attached
        if attached:
            print('Attached Chrome window left open. No tabs or browser contexts were closed.', flush=True)
        result['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
        result['events'] = store.history(run_id)
        (directory / 'report.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        if owns_lock:
            store.release(run_id)
        print('Report:', directory / 'report.json', flush=True)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    if args.demo_wifi_network is not None:
        if args.mode != 'local' or not args.demo_show_more:
            print('--demo-wifi-network works only with the local --demo-show-more run.', file=sys.stderr)
            return 2
        if not args.demo_wifi_network.strip() or args.demo_wifi_network.startswith('-'):
            print('Provide the exact name of a saved Wi-Fi network.', file=sys.stderr)
            return 2
        if sys.platform != 'darwin' or not WIFI_SWITCH_SCRIPT.is_file():
            print('Automatic demo Wi-Fi switching requires macOS and the existing wifi-switch-test/wifi_switch.py helper.', file=sys.stderr)
            return 2
    if args.pause_for_wifi and not args.demo_show_more:
        print('--pause-for-wifi requires --demo-show-more.', file=sys.stderr)
        return 2
    if args.demo_show_more:
        args.demo = True
        if args.base_url or args.input_source != 'local' or args.serve_only:
            print('--demo-show-more uses the built-in local fixture server and Excel templates.', file=sys.stderr)
            return 2
    if args.dashboard_port < 1 or args.dashboard_port > 65535:
        print('dashboard-port must be 1–65535', file=sys.stderr)
        return 2
    if not 1 <= args.manual_timeout <= 1800:
        print('manual-timeout must be 1–1800 seconds', file=sys.stderr)
        return 2
    if args.show_more_retries < 0 or args.max_find_centre_retries < 0:
        print('Retry counts must be 0 or greater.', file=sys.stderr)
        return 2
    if args.retry_delay < 0 or args.wifi_switch_interval <= 0:
        print('retry-delay must be >= 0 and wifi-switch-interval must be > 0.', file=sys.stderr)
        return 2
    if args.wifi_sheet_url and args.wifi_workbook:
        print('Use either --wifi-sheet-url or --wifi-workbook, not both.', file=sys.stderr)
        return 2
    if args.mode == 'website' and (args.demo or args.headless or args.pause_local_declaration or args.serve_only or args.dashboard):
        print('Website mode requires a visible browser and real enabled workbook rows. Local test shortcuts are not supported.', file=sys.stderr)
        return 2
    store = None
    try:
        if args.accept_learner_declaration and args.mode != 'website':
            raise InputError('--accept-learner-declaration is for the learner\'s own website-mode run; local demo already automates the fictional declaration')
        if args.connect_url:
            validate_connect_url(args.connect_url)
            if args.mode != 'website' or args.close:
                raise InputError('--connect-url requires --mode website and cannot be combined with --close')
        if args.serve_only:
            with serve(args.port) as url:
                print('Saved HTML flow:', url, flush=True)
                print('Press Ctrl+C to stop.', flush=True)
                while True:
                    time.sleep(1)
        if args.dashboard:
            if args.demo or args.validate_only or args.prepare_queue or args.unlock or args.connect_url:
                raise InputError('--dashboard cannot be combined with run, demo, validation, queue preparation, unlock, or browser options')
            from .dashboard import DashboardOptions, run_dashboard
            run_dashboard(DashboardOptions(
                input_source=args.input_source, candidates=args.candidates, centres=args.centres,
                sheets_config=args.sheets_config, google_credentials=args.google_credentials,
                centres_url=args.centres_url, candidates_url=args.candidates_url,
            ), args.dashboard_port, args.open_dashboard)
            return 0
        store = Store(args.data_dir)
        if args.unlock:
            store.unlock(args.unlock)
            print('Local lock cleared. This does not cancel or restore any website appointment.')
            return 0
        if args.input_source == 'local' and (args.centres_url or args.candidates_url):
            raise InputError('Google Sheets URL options require --input-source google')
        if args.input_source=='google':
            print('Input source: Google Sheets ('+('read-only demo download' if args.demo else 'authenticated service-account API')+').',flush=True)
        else:
            print(f'Input source: local Excel. Candidates: {args.candidates.resolve()}',flush=True)
        queue=None
        candidates=[]
        if args.input_source == 'google':
            try:
                config = json.loads(args.sheets_config.read_text(encoding='utf-8'))
                if not isinstance(config, dict):
                    raise ValueError
            except (OSError, ValueError):
                raise InputError('Cannot read Google Sheets configuration; check --sheets-config JSON') from None
            if args.demo:
                # Explicit demo remains read-only and never changes real row statuses.
                with TemporaryDirectory(prefix='driving-test-inputs-') as directory:
                    candidate_path = download_sheet(args.candidates_url or config.get('candidates_url', ''), Path(directory) / 'candidates.xlsx', 'Candidates')
                    centres = load_centres(args.centres)
                    candidates = load_candidates(candidate_path, centres, True)
            else:
                client=Sheets(args.google_credentials)
                candidate_table=client.table(args.candidates_url or config.get('candidates_url',''),'Candidates',{'licence_number'})
                queue=StatusQueue(candidate_table)
                centres=load_centres(args.centres) if not args.prepare_queue else {}
        else:
            centres = load_centres(args.centres)
            if args.demo:
                candidates = load_candidates(args.candidates, centres, demo=True, demo_show_more=args.demo_show_more)
            else:
                queue=StatusQueue(LocalTable(args.candidates))
        if args.prepare_queue:
            if queue is None:
                raise InputError('--prepare-queue cannot be used with --demo')
            queue.prepare()
            print('Status/Error columns ready. Blank candidate statuses defaulted to Pending. No browser started.',flush=True)
            return 0
        if args.validate_only:
            if queue:
                candidates=[item.candidate(centres) for item in queue.pending()]
            print(f'Inputs valid ({args.input_source}): {len(centres)} centres, {len(candidates)} selected enabled candidate(s). No browser started.', flush=True)
            return 0
        notifier=None if args.demo_show_more else load_notifier(args.telegram_config)
        if queue:
            queue.prepare()
            if not queue.pending():
                print('No Pending candidate rows. No browser started.',flush=True)
                return 0
        if args.mode == 'website':
            for candidate in candidates:
                if 'DEMO' in candidate.licence_number.get_secret_value().upper():
                    raise InputError('Example licence references cannot be used in website mode')
                if candidate.date_to < date.today():
                    raise InputError('An enabled candidate date range is in the past')
            if args.accept_learner_declaration:
                print('Learner self-service declaration authorised for the first Pending row only. The option confirms that this is your own candidate record.', flush=True)
        args.wifi_switcher, proxy_bridge = build_ip_rotator(args)
        if args.mode == 'website':
            if isinstance(args.wifi_switcher, ProxyRotator):
                print(f'Website mode: positive flow keeps the current proxy IP; retries Show more and Find test centres with proxy rotation every {args.wifi_switch_interval:g}s when no dates are available.', flush=True)
            elif args.wifi_switcher is not None:
                print(f'Website mode: positive flow keeps the current Wi-Fi; retries Show more and Find test centres with Wi-Fi switching every {args.wifi_switch_interval:g}s when no dates are available.', flush=True)
            else:
                print('Website mode: positive flow makes no IP changes; search retries enabled.' if resolve_retry_enabled(args)
                      else 'Website mode is unverified. No CAPTCHA bypass, IP rotation, repeated polling or payment automation.', flush=True)
        if args.demo_show_more:
            print('DEMO: four centre lists. Loading list 3 simulates one disconnect. The saved Brentwood appointment appears on list 4.', flush=True)
        elif args.demo:
            print('DEMO: fictional candidate; in-memory preferences set to Brentwood, 27 April 2027, 09:00–10:00 UK time. Input workbooks are unchanged.', flush=True)
        selectors = json.loads((ROOT / 'config' / 'selectors.json').read_text())
        with ExitStack() as stack:
            if proxy_bridge is not None:
                stack.callback(proxy_bridge.stop)
            if args.base_url:
                base = args.base_url
            elif args.mode == 'local':
                base = stack.enter_context(serve())
            else:
                base = 'https://www.gov.uk/book-driving-test'
            validate_url(base, args.mode)
            browser=None
            def get_browser():
                nonlocal browser
                if browser is None:
                    playwright = stack.enter_context(sync_playwright())
                    if args.connect_url:
                        browser = playwright.chromium.connect_over_cdp(args.connect_url, timeout=30000)
                        print('Attached to existing Chrome. Later candidates require manual declaration confirmation.', flush=True)
                        return browser
                    options = {'headless': args.headless}
                    if proxy_bridge is not None:
                        options['proxy'] = {'server': proxy_bridge.proxy_url}
                    if args.channel != 'chromium':
                        options['channel'] = args.channel
                    browser = playwright.chromium.launch(**options)
                    stack.callback(browser.close)
                return browser
            if queue:
                previous_status = None
                def runner(candidate,run_id,on_handover):
                    nonlocal previous_status
                    if args.mode=='website':
                        if 'DEMO' in candidate.licence_number.get_secret_value().upper():
                            return {'status':'INPUT_ERROR','error':'Example licence references cannot be used in website mode'}
                        if candidate.date_to<date.today():
                            return {'status':'INPUT_ERROR','error':'Candidate date range is in the past'}
                    browser = get_browser()
                    settings = args
                    if args.connect_url and previous_status in ('NO_MATCH', 'ALREADY_BOOKED'):
                        from copy import copy
                        settings = copy(args)
                        settings.accept_learner_declaration = False
                        print(f'[{candidate.candidate_id}] Starting the next candidate. The learner must confirm their declaration in Chrome.', flush=True)
                        page = attached_page(browser)
                        Workflow(page, candidate, centres, selectors,
                                 lambda status, message: print(f'[{candidate.candidate_id}] {status}: {message}', flush=True),
                                 mode='website', manual_timeout=args.manual_timeout).guard()
                        page.goto('https://driverpracticaltest.dvsa.gov.uk/application', wait_until='domcontentloaded')
                    result = process(browser,candidate,centres,settings,store,base,selectors,run_id=run_id,on_handover=on_handover)
                    previous_status = result['status']
                    return result
                results=run_queue(queue,centres,runner,store,notify=notifier,
                                  limit=1 if (args.one_candidate or (args.mode == 'website' and not args.connect_url)) else None,
                                  runner_accepts_handover=True, continue_only_no_match=bool(args.connect_url))
                for result in results:
                    if result.get('run_id'):
                        report=args.results_dir.resolve()/result['run_id']/'report.json'
                        report.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
            else:
                def demo_handover(candidate, result):
                    if args.demo_show_more or result.get('status') != 'PAYMENT_HANDOVER':
                        return
                    if notifier is None:
                        result['notification_pending'] = True
                        print('DEMO: Telegram is not enabled; no test notification sent.', flush=True)
                        return
                    try:
                        notifier(candidate, result)
                        result['notification_sent'] = True
                        print('DEMO: Telegram accepted the fictional payment-page test notification.', flush=True)
                    except Exception as error:
                        result['notification_sent'] = False
                        result['notification_error'] = safe_error(error, candidate)
                        print('DEMO: Telegram notification failed: ' + result['notification_error'], flush=True)
                results = [process(get_browser(), candidate, centres, args, store, base, selectors,
                                   on_handover=lambda result: demo_handover(candidate, result)) for candidate in candidates]
            return 0 if all(r['status'] in ['CANDIDATE_DETAILS_COMPLETE', 'PAYMENT_HANDOVER'] and r.get('queue_status')!='Failed' and r.get('notification_sent') is not False for r in results) else 1
    except (InputError, BusyLicence) as error:
        print(str(error), file=sys.stderr)
        return 2
    except PlaywrightError:
        if args.connect_url:
            print('Could not connect/use existing Chrome. Check the debugging endpoint in --connect-url and keep one DVSA application tab open. No fallback browser was launched.', file=sys.stderr)
            return 2
        print('Could not launch/use the browser. Install dependencies and run: python -m playwright install chromium. macOS 13 requires the pinned 1.56.0 dependency. Raw browser error omitted.', file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print('Could not access the local project data or server. Check file permissions and whether the chosen port is in use.', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('Stopped.', file=sys.stderr)
        return 130
    finally:
        if store:
            store.close()
