from datetime import datetime, timezone
import re
import time
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
from playwright.sync_api import expect, Error as PlaywrightError, TimeoutError as PlaywrightTimeout
from .models import normalize, WEEKDAYS

WORKFLOW_BUILD = '2026-12-10.3'
CONNECTION_ERRORS = (
    'net::ERR_INTERNET_DISCONNECTED',
    'net::ERR_NETWORK_CHANGED',
    'net::ERR_NAME_NOT_RESOLVED',
    'net::ERR_CONNECTION_ABORTED',
    'net::ERR_CONNECTION_RESET',
    'net::ERR_ADDRESS_UNREACHABLE',
)
CONNECTION_RECOVERY_SECONDS = 30

class WorkflowStop(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Workflow:
    retry_on_no_match = False
    show_more_retries = 3
    max_find_centre_retries = None
    retry_delay = 1.0
    wifi_switcher = None
    wifi_switch_interval = 15.0
    unavailable_seen = False
    in_retry_loop = False
    last_wifi_switch = None
    search_page_url = None

    def __init__(self, page, candidate, centres, selectors, emit, mode='local', manual_timeout=180,
                 stop_at='payment', pause_local=False, accept_learner_declaration=False,
                 retry_on_no_match=False, show_more_retries=3, max_find_centre_retries=None,
                 retry_delay=1.0, wifi_switcher=None, wifi_switch_interval=15.0):
        self.page, self.candidate, self.centres, self.s, self.emit = page, candidate, centres, selectors, emit
        self.mode, self.manual_timeout, self.stop_at, self.pause_local = mode, manual_timeout, stop_at, pause_local
        self.accept_learner_declaration = accept_learner_declaration
        self.retry_on_no_match = retry_on_no_match
        self.show_more_retries = max(0, int(show_more_retries))
        self.max_find_centre_retries = max_find_centre_retries
        self.retry_delay = max(0.0, float(retry_delay))
        self.wifi_switcher = wifi_switcher
        self.wifi_switch_interval = max(0.01, float(wifi_switch_interval))
        self.unavailable_seen = False
        self.in_retry_loop = False
        self.last_wifi_switch = None
        self.search_page_url = None
        self.selection = None
        self.hold_started = None
        self.completed = []
        self.advertised_dates = {}
        self.step_started = time.monotonic()
        self.show_more_clicks = 0
        self.show_more_retries_count = 0
        self.find_centre_retry_count = 0
        self.switch_attempts = 0
        self.switch_successes = 0
        self.switch_failures = 0
        self.same_ip_switches = 0
        self.requests_on_current_ip = 0
        self.last_proxy_request_at = None
        self.current_ip = ''

    def loc(self, key):
        locator = self.page.locator(self.s[key])
        if key == 'more_centres':
            label = re.compile(r'^\s*Show more results\s*$', re.I)
            locator = locator.or_(self.page.get_by_role('button', name=label)).or_(
                self.page.get_by_role('link', name=label)).filter(visible=True)
            if locator. count() > 1:
                raise WorkflowStop('AMBIGUOUS_CONTROL', 'More than one visible Show more results control was found. No pagination click attempted.')
        if key == 'licence_number':
            # Both identifiers are present in the supplied licence-page capture.
            # Support a changed ID without guessing from unrelated text inputs.
            locator = locator.or_(self.page.locator('input[name="driverLicenceNumber"]')).filter(visible=True)
            if locator.count() > 1:
                raise WorkflowStop('AMBIGUOUS_FORM', 'More than one visible driving-licence field was found. No candidate data entered.')
        return locator

    def check_stop_conditions(self, read_timeout=None):
        if self.page.is_closed():
            raise WorkflowStop('BROWSER_CLOSED', 'The workflow browser was closed.')
        if self.hold_started and time.monotonic() - self.hold_started > 15 * 60:
            raise WorkflowStop('SELECTION_EXPIRED', 'The observed 15-minute selection window elapsed. No further action taken.')
        snapshot = self.page.locator('body').evaluate(
            '(body) => ({text: body.innerText, headings: Array.from(document.querySelectorAll("h1,h2"), el => el.textContent).join(" ")})',
            timeout=read_timeout)
        text, headings = snapshot['text'], snapshot['headings']
        if re.search(r'Access Denied|Error\s*(15|16)\b', headings, re.I) or re.search(r'you have been blocked by DVSA|this request was blocked', text, re.I):
            code = re.search(r'Error\s*(15|16)\b', headings, re.I)
            detail = f' (Error {code.group(1)})' if code else ''
            raise WorkflowStop('BLOCKED', f'The service reported a security block{detail}. No bypass or retry.')
        if re.search(r'search limit reached', headings, re.I):
            raise WorkflowStop('SEARCH_LIMIT', 'The service reported a search limit. No retry.')
        if re.search(r"you\s+can(?:not|['’]t)\s+book\s+a\s+test\s+for\s+this\s+category", text, re.I):
            raise WorkflowStop('ONLINE_ACCESS_RESTRICTED',
                               'DVSA says you cannot book a test for this category. This message is listed in DVSA online-access suspension guidance. '
                               'The learner should contact DVSA on 0300 200 1122 to confirm the restriction or request a review. No retry or alternative category selected.')
        if re.search(r'session (has )?expired|session timed out', text, re.I):
            raise WorkflowStop('SESSION_EXPIRED', 'The browser session expired.')
        return text

    def guard(self):
        text = self.check_stop_conditions()
        challenge = self.page.locator('iframe[src*="hcaptcha"],iframe[src*="recaptcha"],iframe[title*="challenge" i],.h-captcha,.g-recaptcha')
        def challenge_pending():
            visible = any(challenge.nth(i).is_visible() for i in range(challenge.count()))
            if not visible:
                return False
            response_present = self.page.locator('[name="h-captcha-response"],[name="g-recaptcha-response"]').evaluate_all('(nodes)=>nodes.some(n=>Boolean(n.value))')
            return not response_present
        if challenge_pending():
            # Observe only whether the manually generated response exists. Never read/store a token.
            self.wait_manual('CAPTCHA', lambda: not challenge_pending())
        if re.search(r'you are in (a|the) queue|waiting room|estimated wait', text, re.I):
            self.wait_manual('QUEUE', lambda: not re.search(r'you are in (a|the) queue|waiting room|estimated wait', self.page.locator('body').inner_text(timeout=500), re.I))

    def wait_manual(self, kind, done):
        instruction = ('Read the declaration and tick its checkbox yourself in this same tab. '
                       'The bot clicks Agree and continue after your confirmation, then resumes at the driving-licence field.'
                       if kind == 'LEARNER_DECLARATION' else
                       'Complete the intervention manually in this same browser. Automation is paused.')
        self.emit('WAITING_FOR_USER', f'{kind}: {instruction} Waiting up to {self.manual_timeout:g} seconds.')
        deadline = time.monotonic() + self.manual_timeout
        next_report = 0
        last_state = ''
        while time.monotonic() < deadline:
            if self.page.is_closed():
                raise WorkflowStop('BROWSER_CLOSED', 'The browser closed during manual intervention.')
            try:
                # Do not recursively invoke CAPTCHA/queue waits, but still stop on
                # blocks, search limits and expired sessions during intervention.
                self.check_stop_conditions(read_timeout=min(500, max(1, (deadline - time.monotonic()) * 1000)))
                if kind == 'LEARNER_DECLARATION':
                    others = [p for p in self.page.context.pages if p != self.page and not p.is_closed()
                              and urlsplit(p.url).hostname == 'driverpracticaltest.dvsa.gov.uk']
                    if others:
                        raise WorkflowStop('UNEXPECTED_TAB', 'Another DVSA tab is open. Complete the declaration in the original attached tab; no candidate data entered.')
                if done():
                    self.emit('RESUMING', f'{kind}: the next expected screen is visible; continuing automatically.')
                    return
                if kind == 'LEARNER_DECLARATION' and time.monotonic() >= next_report:
                    declaration_visible = self.loc('declaration').is_visible()
                    last_state = ('Declaration is still visible; waiting for learner confirmation or the next screen.' if declaration_visible else
                                  'Declaration is no longer visible, but the driving-licence field was not detected in this tab.')
                    self.emit('WAITING_FOR_USER', f'{kind}: {last_state}')
                    next_report = time.monotonic() + 15
            except PlaywrightTimeout:
                # The document can temporarily have no body during a human's
                # navigation. A short DOM-read timeout must not end the longer
                # manual wait. Observe again; never re-click or reload the page.
                last_state = 'The page is loading or its content is temporarily unavailable; waiting for the next screen.'
                if time.monotonic() >= next_report:
                    self.emit('WAITING_FOR_USER', f'{kind}: {last_state}')
                    next_report = time.monotonic() + 15
            except PlaywrightError as error:
                # A human-triggered navigation can replace the document between
                # DOM checks. Retry observation only, never repeat a submission.
                if not any(message in str(error) for message in ['Execution context was destroyed', 'Cannot find context with specified id']):
                    raise
            self.page.wait_for_timeout(500)
        detail = f' {last_state}' if last_state else ''
        raise WorkflowStop('USER_ACTION_REQUIRED', f'{kind}: the expected next screen was not detected within {self.manual_timeout:g} seconds.{detail} No automatic retry. Inspect the current browser and report before restarting.')

    def wait_for_declaration(self):
        attempted = False

        def ready():
            nonlocal attempted
            # The operator may already have clicked Continue. Do not submit again.
            if self.loc('licence_number').is_visible():
                return True
            declaration = self.loc('declaration')
            button = self.page.locator('#candidate-declaration-submit')
            if (not attempted and declaration.is_visible() and declaration.is_checked(timeout=500)
                    and button.is_visible() and button.is_enabled()):
                # Never check the learner's personal declaration in website mode.
                # Reserve the one click before acting so a navigation timeout
                # cannot cause a duplicate submission on the next observation.
                attempted = True
                self.emit('CONTINUING', 'Learner declaration checkbox is checked. Clicking Agree and continue once.')
                self.click_next(button)
            return self.loc('licence_number').is_visible()

        self.wait_manual('LEARNER_DECLARATION', ready)

    def fill(self, locator, value, label):
        self.guard()
        expect(locator).to_be_visible()
        locator.fill(str(value))
        expect(locator).to_have_value(str(value))
        if not locator.evaluate('(el)=>el.checkValidity()'):
            raise WorkflowStop('VALIDATION_FAILED', f'The form rejected {label}. Values are omitted from the report.')

    def click_next(self, locator):
        started = time.monotonic()
        self.guard()
        guarded = time.monotonic()
        locator.click()
        clicked = time.monotonic()
        # Subsequent steps wait for their required controls without a fixed pause.
        self.guard()
        finished = time.monotonic()
        self.emit('TIMING', f'Click: {round((clicked-guarded)*1000)} ms; pre/post checks: {round(((guarded-started)+(finished-clicked))*1000)} ms (checks may include manual waits).')

    def click_and_wait(self, key, next_selector):
        self.click_next(self.loc(key))
        self.wait_visible(self.page.locator(next_selector))

    def wait_visible(self, locator, timeout=60000):
        # Observe the current page only: never repeat navigation or form submission.
        # Manual CAPTCHA/queue intervention has its own timeout, outside this budget.
        remaining = timeout / 1000
        while remaining > 0:
            self.guard()
            started = time.monotonic()
            try:
                locator.wait_for(state='visible', timeout=min(500, remaining * 1000))
            except PlaywrightTimeout:
                remaining -= time.monotonic() - started
                if remaining <= 0:
                    self.guard()
                    raise
            else:
                self.guard()
                return

    def completed_step(self, number):
        now = time.monotonic()
        self.emit('TIMING', f'Step {number} elapsed: {round((now-self.step_started)*1000)} ms (includes page loading and any manual waits).')
        self.step_started = now
        self.completed.append(number)
        self.emit('STEP_COMPLETE', f'Step {number} of 6 completed and verified.')

    def calendar_matches(self, centre):
        for heading in self.page.locator('h1').all_text_contents():
            label = re.sub(r'^(test date time|test centre|test date)\s*', '', normalize(heading))
            if label == normalize(centre.centre_name):
                return True
        return False

    @staticmethod
    def radio_label(control):
        return control.locator('xpath=ancestor::label[1]')

    def radio_visible(self, control):
        label = self.radio_label(control)
        return control.is_visible() or (label.count() == 1 and label.is_visible())

    def run(self, base_url, navigate=True):
        c = self.candidate
        action = 'Opening' if navigate else 'Using the existing browser tab for'
        self.emit('OPENING', f'{action} the {self.mode} flow. No payment automation. Build: {WORKFLOW_BUILD}')
        weekdays = ', '.join(c.allowed_weekdays) if c.allowed_weekdays else 'Any day'
        calendar_preference = 'calendar dates limited to the supplied range'
        self.emit('SEARCH_PREFERENCES', f'Initial DVSA search date {c.date_from.isoformat()}; {calendar_preference}; '
                  f'UK time {c.time_from.isoformat()} through {c.time_to.isoformat()}; weekdays: {weekdays}; '
                  f'{len(c.centre_ids) if c.centre_ids else sum(centre.enabled for centre in self.centres.values())} approved centre(s); '
                  f'centre selection: {"explicit preferences" if c.centre_ids else "postcode results within the approved list"}.')
        if navigate:
            self.page.goto(base_url, wait_until='domcontentloaded')
        self.guard()
        if not navigate and not self.loc('test_type').is_visible():
            raise WorkflowStop('ATTACH_ERROR', 'The existing tab must show the initial test-type choices. Later steps are not resumed; no navigation or form filling performed.')
        if not self.loc('test_type').is_visible():
            start = self.page.get_by_role('button', name=re.compile('^Start now')).or_(self.page.get_by_role('link', name=re.compile('^Start now')))
            self.click_next(start.first)
        self.wait_visible(self.loc('test_type'))
        self.click_next(self.loc('test_type'))
        # The declaration is a separate intermediate screen, not a CAPTCHA or candidate data field.
        self.loc('declaration').wait_for(state='visible')
        if (self.mode == 'local' and not self.pause_local) or self.accept_learner_declaration:
            self.guard()
            if self.mode == 'website':
                self.emit('DECLARATION_AUTHORISED', 'Using the explicit learner self-service declaration option. Accepting and continuing once.')
            self.loc('declaration').check()
            self.click_next(self.page.locator('#candidate-declaration-submit'))
        else:
            self.wait_for_declaration()
        self.loc('licence_number').wait_for(state='visible')
        self.completed_step(1)

        self.emit('AUTOFILLING', 'Filling licence details and configured conditional choices.')
        self.fill(self.loc('licence_number'), c.licence_number.get_secret_value(), 'licence_number')
        self.loc('extended_yes' if c.extended_test else 'extended_no').check()
        self.loc('special_yes' if c.special_requirements else 'special_no').check()
        if c.special_requirements:
            if c.welsh_speaking_examiner:
                self.loc('welsh').check()
            for code in c.special_requirement_codes:
                self.page.locator(f'input[name="specialNeedTypes"][value="{code}"]').check()
        self.click_next(self.loc('licence_continue'))
        self.check_existing_booking()
        self.completed_step(2)
        if self.loc('date_guidance_continue').is_visible():
            self.click_next(self.loc('date_guidance_continue'))
        self.loc('preferred_date').wait_for(state='visible')
        # date_from establishes the initial search; all selections stay in range.
        self.fill(self.loc('preferred_date'), c.date_from.strftime('%d/%m/%y'), 'preferred_date')
        self.loc('preferred_date').press('Tab')
        self.fill(self.loc('instructor'), c.instructor_reference, 'instructor_reference')
        self.click_and_wait('licence_continue', self.s['search_location'])
        self.completed_step(3)

        self.emit('SEARCHING', 'Matching displayed results against approved Excel centre keys.')
        best = self.find_appointment_with_retries()
        if self.page.url != best['href']:
            self.page.goto(best['href'], wait_until='domcontentloaded')
        self.guard()
        if not self.calendar_matches(best['centre']):
            raise WorkflowStop('CENTRE_MISMATCH', 'Calendar identity changed before final appointment selection.')
        slot = self.page.locator(f'input[name="slotTime"][value="{best["epoch_ms"]}"]')
        if not self.radio_visible(slot):
            self.page.locator(f'a.BookingCalendar-dateLink[data-date="{best["date_link"]}"]').click()
        if slot.is_visible():
            slot.check()
        else:
            label = self.radio_label(slot)
            expect(label).to_be_visible()
            label.click()
        expect(slot).to_be_checked()
        self.hold_started = time.monotonic()
        self.click_next(self.loc('slot_continue'))
        warning = self.page.locator(self.s['slot_warning_continue'] + ':visible')
        if warning.count():
            self.click_next(warning.first)
        self.loc('candidate_form').wait_for(state='visible')
        self.selection = {'centre_id': best['centre'].centre_id, 'centre_name': best['centre'].centre_name,
                          'starts_at_utc': best['instant'].isoformat(),
                          'starts_at_uk': best['instant'].astimezone(ZoneInfo('Europe/London')).isoformat()}
        self.completed_step(5)

        self.emit('AUTOFILLING', 'Filling candidate details from the selected Excel row.')
        self.fill_candidate()
        self.completed_step(6)
        if self.stop_at == 'payment':
            self.click_and_wait('candidate_continue', self.s['payment'])
            self.emit('PAYMENT_HANDOVER', 'Candidate details accepted. Payment page reached; no payment fields accessed and no booking confirmed.')
            status = 'PAYMENT_HANDOVER'
        else:
            self.emit('CANDIDATE_DETAILS_COMPLETE', 'All candidate fields filled and validated. Stopped before Next: payment details. No booking confirmed.')
            status = 'CANDIDATE_DETAILS_COMPLETE'
        return {'status': status, 'completed_steps': self.completed, 'selection': self.selection, 'payment_submitted': False, 'booking_confirmed': False}

    def check_existing_booking(self):
        text = self.page.locator('body').inner_text()
        if re.search(r'\b(?:records show\s+)?you already have a booking for this type of test\b', text, re.I):
            raise WorkflowStop('ALREADY_BOOKED', 'DVSA reports an existing booking for this type of test. Verify the existing booking before making changes.')

    @staticmethod
    def is_connection_error(error):
        text = str(error)
        return any(code in text for code in CONNECTION_ERRORS)

    def _current_switch_elapsed(self):
        if self.last_wifi_switch is None:
            return 0.0
        return max(0.0, time.monotonic() - self.last_wifi_switch)

    def _update_current_ip(self, target):
        ip = str(getattr(self.wifi_switcher, 'last_ip', '') or '').strip()
        if not ip and target:
            match = re.search(r'\bIP:\s*([^\s),]+)', str(target))
            if match:
                candidate = match.group(1).strip()
                if candidate.lower() not in ('lookup', 'unknown', 'none'):
                    ip = candidate
        if ip:
            self.current_ip = ip

    def _retry_stats_summary(self):
        ip_part = f'Current IP: {self.current_ip}, ' if self.current_ip else ''
        return (
            f'{ip_part}'
            f'Show more clicks: {self.show_more_clicks}, '
            f'Show more retries: {self.show_more_retries_count}, '
            f'Find centre retries: {self.find_centre_retry_count}, '
            f'Switches worked: {self.switch_successes}/{self.switch_attempts}'
        )

    def _sleep_guarded(self, seconds):
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.guard()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if hasattr(self.page, 'wait_for_timeout'):
                self.page.wait_for_timeout(min(500, remaining * 1000))
            else:
                time.sleep(min(0.5, remaining))

    def _is_slow_cooldown_proxy(self):
        return (
            self.retry_on_no_match
            and self.wifi_switcher is not None
            and getattr(self.wifi_switcher, 'is_proxy', False)
            and self.wifi_switch_interval >= 30
        )

    def _pace_proxy_search(self):
        if not self._is_slow_cooldown_proxy():
            return
        if self.last_wifi_switch is None:
            self.last_wifi_switch = time.monotonic()
        if self.requests_on_current_ip >= 5:
            remaining = max(0.0, self.wifi_switch_interval - (time.monotonic() - self.last_wifi_switch))
            if remaining > 0:
                ip_note = f' ({self.current_ip})' if self.current_ip else ''
                self.emit(
                    'PACING_PROXY',
                    f'Reached {self.requests_on_current_ip} searches on current IP{ip_note}; waiting {remaining:.1f}s for proxy cooldown before rotating IP.',
                )
                self._sleep_guarded(remaining)
            self.maybe_switch_wifi(force=True)
        if self.last_proxy_request_at is not None:
            min_gap = min(2.0, max(0.5, self.wifi_switch_interval / 30.0))
            gap_wait = max(0.0, min_gap - (time.monotonic() - self.last_proxy_request_at))
            if gap_wait > 0:
                self._sleep_guarded(gap_wait)

    def _record_proxy_search(self):
        self.requests_on_current_ip += 1
        self.last_proxy_request_at = time.monotonic()

    def maybe_switch_wifi(self, force=False):
        """Switch Wi-Fi periodically during retries so search-limit blocks never occur."""
        if self.wifi_switcher is None:
            return False
        if not (force or self.in_retry_loop or self.unavailable_seen):
            return False
        now = time.monotonic()
        if self.last_wifi_switch is None:
            self.last_wifi_switch = now
            return False
        elapsed = now - self.last_wifi_switch
        if elapsed < self.wifi_switch_interval:
            return False
        is_proxy = getattr(self.wifi_switcher, 'is_proxy', False)
        self.switch_attempts += 1
        ip_note = f' from {self.current_ip}' if self.current_ip else ''
        self.emit(
            'SWITCHING_PROXY' if is_proxy else 'SWITCHING_WIFI',
            f'Rotating proxy IP{ip_note} after {elapsed:.1f}s on current connection (interval {self.wifi_switch_interval:g}s; attempt #{self.switch_attempts}).'
            if is_proxy else
            f'Switching Wi-Fi{ip_note} after {elapsed:.1f}s on current connection (interval {self.wifi_switch_interval:g}s; attempt #{self.switch_attempts}).',
        )
        cooldown_retries = 10 if (is_proxy and self.wifi_switch_interval >= 30) else 0
        retry = 0
        while True:
            try:
                target = self.wifi_switcher.switch() if hasattr(self.wifi_switcher, 'switch') else self.wifi_switcher()
                break
            except (RuntimeError, OSError) as error:
                lower = str(error).lower()
                is_cooldown = any(phrase in lower for phrase in ('already change ip', 'please wait', 'cooldown'))
                if is_cooldown and retry < cooldown_retries:
                    retry += 1
                    self.emit('PROXY_COOLDOWN_WAIT', f'{error} Waiting 3s for proxy reset ({retry}/{cooldown_retries}).')
                    self._sleep_guarded(3.0)
                    continue
                self.switch_failures += 1
                self.last_wifi_switch = time.monotonic()
                self.emit(
                    'PROXY_ROTATE_FAILED' if is_proxy else 'WIFI_SWITCH_UNCONFIRMED',
                    f'{error} (Switches worked: {self.switch_successes}/{self.switch_attempts}, failed: {self.switch_failures}).',
                )
                return False
        prev_ip = self.current_ip
        same_ip = bool(target and 'same ip as previous' in str(target).lower())
        self.last_wifi_switch = time.monotonic()
        self._update_current_ip(target)
        if not same_ip and prev_ip and self.current_ip and self.current_ip == prev_ip:
            same_ip = True
        if same_ip:
            self.switch_failures += 1
            self.same_ip_switches += 1
            ip_label = self.current_ip or 'unknown'
            if is_proxy:
                self.emit(
                    'PROXY_ROTATE_FAILED',
                    f'Proxy rotation returned SAME IP ({ip_label}); IP did not change. '
                    f'({self._retry_stats_summary()}, failed: {self.switch_failures}).',
                )
            else:
                self.emit(
                    'WIFI_SWITCH_UNCONFIRMED',
                    f'Wi-Fi switch stayed on SAME IP ({ip_label}). '
                    f'({self._retry_stats_summary()}, failed: {self.switch_failures}).',
                )
            return False
        self.switch_successes += 1
        self.requests_on_current_ip = 0
        self.last_proxy_request_at = None
        if is_proxy:
            detail = f'Rotated to {target}.' if target else 'Proxy IP rotated.'
            self.emit('PROXY_ROTATED', f'{detail} ({self._retry_stats_summary()}). Continuing search.')
        else:
            detail = f'Switched Wi-Fi to {target}.' if target else 'Wi-Fi switch confirmed.'
            self.emit('WIFI_SWITCH_CONFIRMED', f'{detail} ({self._retry_stats_summary()}). Continuing search.')
        return True

    def wait_with_wifi_checks(self, seconds):
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.guard()
            self.maybe_switch_wifi()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self.page.wait_for_timeout(min(500, remaining * 1000))

    def goto_with_recovery(self, url):
        try:
            self.page.goto(url, wait_until='domcontentloaded')
        except PlaywrightError as error:
            if not (self.retry_on_no_match and self.is_connection_error(error)):
                raise
            self.refresh_results_after_disconnect(url, self.guard)

    def return_to_centre_search(self):
        self.guard()
        if self.loc('search_location').is_visible() and self.loc('search_submit').is_visible():
            return
        change = self.loc('change_centre')
        if change.count() and change.first.is_visible():
            try:
                self.click_next(change.first)
            except PlaywrightError as error:
                if not (self.retry_on_no_match and self.is_connection_error(error)):
                    raise
                if self.search_page_url:
                    self.goto_with_recovery(self.search_page_url)
            if self.loc('search_location').is_visible() and self.loc('search_submit').is_visible():
                return
        if self.search_page_url:
            self.goto_with_recovery(self.search_page_url)
        try:
            self.wait_visible(self.loc('search_location'), timeout=30000)
        except PlaywrightTimeout:
            self.guard()
            raise WorkflowStop(
                'SESSION_EXPIRED',
                'DVSA left the test-centre search screen while retrying (the booking session expired or redirected). Restart from the initial page.',
            ) from None

    def find_appointment_with_retries(self):
        self.unavailable_seen = False
        self.in_retry_loop = False
        self.last_wifi_switch = time.monotonic()
        if not self.current_ip and self.wifi_switcher is not None and hasattr(self.wifi_switcher, 'current_ip'):
            self.current_ip = self.wifi_switcher.current_ip() or ''
        if not self.retry_on_no_match:
            return self.find_appointment()
        attempt = 0
        try:
            while True:
                try:
                    return self.find_appointment()
                except WorkflowStop as error:
                    if error.status not in ('NO_MATCH', 'NO_APPROVED_CENTRE', 'PAGINATION_STALLED', 'CONNECTION_INTERRUPTED'):
                        raise
                    if self.max_find_centre_retries is not None and attempt >= self.max_find_centre_retries:
                        raise
                except PlaywrightError as error:
                    if not (self.is_connection_error(error) or isinstance(error, PlaywrightTimeout)):
                        raise
                    if self.max_find_centre_retries is not None and attempt >= self.max_find_centre_retries:
                        raise
                    self.emit('WAITING_FOR_CONNECTION', 'Connection or page load interrupted while searching. Retrying search.')
                attempt += 1
                if self.max_find_centre_retries is not None and attempt > self.max_find_centre_retries:
                    raise WorkflowStop('NO_MATCH', 'No matching appointment was found after all Find Centre retries.')
                self.find_centre_retry_count += 1
                self.in_retry_loop = True
                self.maybe_switch_wifi()
                self.wait_with_wifi_checks(self.retry_delay)
                self.maybe_switch_wifi()
                self.return_to_centre_search()
                self.emit(
                    'FIND_CENTRE_RETRY',
                    f'No date availability found after Show more results. Retrying with Find test centres '
                    f'(attempt {attempt}; current switch run time: {self._current_switch_elapsed():.1f}s; {self._retry_stats_summary()}).',
                )
        finally:
            if any((self.show_more_clicks, self.show_more_retries_count, self.find_centre_retry_count, self.switch_attempts)):
                self.emit(
                    'RETRY_SUMMARY',
                    f'Current switch run time: {self._current_switch_elapsed():.1f}s | '
                    f'{self._retry_stats_summary()} (failed: {self.switch_failures}).',
                )

    def find_appointment(self):
        c = self.candidate
        matched, pending = 0, {}
        order = {key: index for index, key in enumerate(self.centres)}
        keys = c.centre_ids or [key for key, centre in self.centres.items() if centre.enabled]
        ranked = keys if c.centers or (c.centre_ids and c.selection_policy == 'centre_first') else sorted(keys, key=lambda key: (self.centres[key].priority, order[key]))
        rank = {key: i for i, key in enumerate(ranked)}
        self.result_centres_seen = set()

        def inspect_ready(results_exhausted):
            while pending:
                key = min(pending, key=lambda item: rank[item])
                # A not-yet-displayed higher-ranked centre may still be available.
                if not results_exhausted and any(earlier not in self.result_centres_seen for earlier in ranked[:rank[key]]):
                    return None
                centre, href = pending.pop(key)
                if 4 not in self.completed:
                    self.completed_step(4)
                self.emit('CENTRES_MATCHED', f'Checking approved centre in priority order: {centre.centre_name}')
                self.guard()
                self.maybe_switch_wifi()
                self._pace_proxy_search()
                self._record_proxy_search()
                self.goto_with_recovery(href)
                self.guard()
                if not self.calendar_matches(centre):
                    raise WorkflowStop('CENTRE_MISMATCH', 'Calendar centre does not match the approved centre. No appointment selected.')
                slots = self.find_slots(centre)
                if slots:
                    return slots[0]
                self.unavailable_seen = True
                self.maybe_switch_wifi()
            return None

        for count, page_choices in self.centre_result_pages(skip_unavailable=True):
            matched += count
            for centre, href in page_choices:
                pending[centre.centre_id] = (centre, href)
            best = inspect_ready(results_exhausted=False)
            if best is not None:
                return best
        best = inspect_ready(results_exhausted=True)
        if best is not None:
            return best
        if not matched:
            raise WorkflowStop('NO_APPROVED_CENTRE', 'None of the displayed search results matched the approved centre names and identifiers. No appointment calendar was inspected. Check the centre preferences and the current results page.')
        date_scope = 'the supplied date range'
        raise WorkflowStop('NO_MATCH', f'No matching appointment was found in {date_scope} and approved centres, within the configured time window and any weekday restrictions. No repeated search was started.')

    def find_centres(self):
        results = {}
        for _, choices in self.centre_result_pages():
            for centre, href in choices:
                results[centre.centre_id] = (centre, href)
        return [results[key] for key in self.candidate.centre_ids if key in results]

    def centre_result_pages(self, skip_unavailable=False):
        c = self.candidate
        if self.loc('search_location').is_visible():
            self.search_page_url = self.page.url
        self.fill(self.loc('search_location'), c.search_location, 'search_location')
        failed_connection = []

        def on_search_fail(request):
            if request.is_navigation_request() and request.failure in CONNECTION_ERRORS:
                failed_connection.append(request.failure)

        if self.retry_on_no_match:
            if self.requests_on_current_ip > 0:
                self._pace_proxy_search()
            self._record_proxy_search()
            self.page.on('requestfailed', on_search_fail)
        try:
            self.click_next(self.loc('search_submit'))
        finally:
            if self.retry_on_no_match:
                self.page.remove_listener('requestfailed', on_search_fail)
        if failed_connection:
            raise PlaywrightError(failed_connection[-1])
        keys = c.centre_ids or [key for key,centre in self.centres.items() if centre.enabled]
        approved = {normalize(self.centres[key].centre_name):self.centres[key] for key in keys}
        seen, pages, offered = set(), set(), set()
        self.result_centres_seen = seen
        while True:
            self.guard()
            if self.retry_on_no_match:
                if self.page.url.startswith('chrome-error://'):
                    raise PlaywrightError('net::ERR_INTERNET_DISCONNECTED')
                self.wait_visible(self.loc('centre_links').first, timeout=30000)
            else:
                self.loc('centre_links').first.wait_for(state='visible')
            links = self.loc('centre_links')
            signature = tuple(links.evaluate_all('(nodes)=>nodes.map(n=>n.id)'))
            if signature in pages:
                raise WorkflowStop('PAGINATION_STALLED', 'Show more returned an already inspected centre list. No repeated click attempted.')
            pages.add(signature)
            count, choices = 0, []
            for i in range(links.count()):
                link = links.nth(i)
                heading = link.locator('h4,h2')
                name = heading.first.inner_text().strip() if heading.count() else link.inner_text().strip()
                # Availability can be included in the heading instead of h5.
                # Strip only known suffixes, preserving exact centre matching.
                name = re.sub(r'\s+[–—-]\s+(?:no tests found on any date|available tests around \d{1,2}/\d{1,2}/\d{4})\s*$', '', name, flags=re.I)
                code = (link.get_attribute('id') or '').removeprefix('centre-name-')
                centre = approved.get(normalize(name))
                if centre is None:
                    continue
                if centre.dvsa_centre_id and code != centre.dvsa_centre_id:
                    raise WorkflowStop('CENTRE_MISMATCH', 'A matching name has a different recorded DVSA centre identifier.')
                first_seen = centre.centre_id not in seen
                if first_seen:
                    seen.add(centre.centre_id)
                    count += 1
                hint = link.inner_text()
                if skip_unavailable and re.search(r'no tests found on any date', hint, re.I):
                    self.unavailable_seen = True
                    if first_seen:
                        self.emit('CENTRE_UNAVAILABLE', f'{centre.centre_name}: the displayed result reports no tests on any date.')
                    continue
                advertised = re.search(r'available tests around\s+(\d{1,2}/\d{1,2}/\d{4})', hint, re.I)
                advertised_date = None
                if advertised:
                    try:
                        advertised_date = datetime.strptime(advertised.group(1), '%d/%m/%Y').date()
                    except ValueError:
                        pass
                if skip_unavailable:
                    # Show more can repeat earlier rows. Inspect a calendar once
                    # per displayed availability hint within this search.
                    offer = (centre.centre_id, advertised_date)
                    if offer in offered:
                        continue
                    offered.add(offer)
                if advertised_date is None:
                    self.advertised_dates.pop(centre.centre_id, None)
                else:
                    self.advertised_dates[centre.centre_id] = advertised_date
                choices.append((centre, link.evaluate('(a)=>a.href')))
            results_url = self.page.url
            yield count, choices
            if not skip_unavailable and all(key in seen for key in keys):
                return
            # Calendar inspection may have left the results page. Reopen the
            # observed results URL, never construct a session/execution URL.
            if self.page.url != results_url or any(self.calendar_matches(centre) for centre,_ in choices):
                self.goto_with_recovery(results_url)
                self.guard()
                self.wait_visible(self.loc('centre_links').first)
            if not self.load_more_centres(results_url, seen_pages=pages):
                return

    def load_more_centres(self, results_url, seen_pages=None):
        origin = urlsplit(results_url)
        interrupted = []
        service_errors = set()
        non_get_requested = False

        def is_pagination_request(request):
            url = urlsplit(request.url)
            if (request.resource_type not in ('document', 'xhr', 'fetch')
                    or (url.scheme, url.netloc) != (origin.scheme, origin.netloc)):
                return False
            try:
                return request.frame == self.page.main_frame
            except PlaywrightError:
                # Service-worker requests can have no associated page frame.
                return False

        def observe_request(request):
            nonlocal non_get_requested
            if is_pagination_request(request) and request.method != 'GET':
                non_get_requested = True

        def observe_failure(request):
            if is_pagination_request(request) and request.failure in CONNECTION_ERRORS:
                interrupted.append(request)

        def observe_response(response):
            if response.status in (403, 429) and is_pagination_request(response.request):
                service_errors.add(response.status)

        def check_service_errors():
            if 429 in service_errors:
                raise WorkflowStop('SEARCH_LIMIT', 'The service returned HTTP 429 during pagination. No retry.')
            if 403 in service_errors:
                raise WorkflowStop('BLOCKED', 'The service returned HTTP 403 during pagination. No retry.')

        def advanced(ids, previous_ids):
            if not ids or ids == previous_ids:
                return False
            if self.retry_on_no_match and seen_pages is not None and ids in seen_pages:
                return False
            return True

        total_attempts = 1 + self.show_more_retries if self.retry_on_no_match else 2
        listeners = (('request', observe_request), ('requestfailed', observe_failure), ('response', observe_response))
        for event, listener in listeners:
            self.page.on(event, listener)
        try:
            for attempt in range(total_attempts):
                self.guard()
                check_service_errors()
                if self.retry_on_no_match:
                    self.maybe_switch_wifi()
                    self._pace_proxy_search()
                more = self.loc('more_centres')
                if not more.is_visible() or not self.usable_navigation_control(more):
                    return False
                previous_ids = tuple(self.loc('centre_links').evaluate_all('(nodes)=>nodes.map(n=>n.id)'))
                if attempt == 0:
                    self.show_more_clicks += 1
                    self.emit(
                        'MORE_CENTRES',
                        f'No selected match yet. Loading the next displayed centre results once '
                        f'(current switch run time: {self._current_switch_elapsed():.1f}s; {self._retry_stats_summary()}).',
                    )
                else:
                    self.show_more_retries_count += 1
                    self.emit(
                        'MORE_CENTRES_RETRY',
                        f'Retrying Show more results (attempt {attempt} of {self.show_more_retries}; '
                        f'current switch run time: {self._current_switch_elapsed():.1f}s; {self._retry_stats_summary()}).',
                    )
                self._record_proxy_search()
                try:
                    more.click()
                    self.page.wait_for_function('''(old) => {
                        const ids = [...document.querySelectorAll('a.test-centre-details-link')].map(link => link.id);
                        return ids.length > 0 && JSON.stringify(ids) !== JSON.stringify(old);
                    }''', arg=list(previous_ids), timeout=5000)
                except PlaywrightError as error:
                    check_service_errors()
                    if not interrupted:
                        if not isinstance(error, PlaywrightTimeout):
                            if self.retry_on_no_match and self.is_connection_error(error):
                                interrupted.append(None)
                            else:
                                raise
                        if not interrupted:
                            self.guard()
                            if not self.retry_on_no_match:
                                raise WorkflowStop('PAGINATION_STALLED', 'Show more did not load new centre results. No repeated click attempted.') from None
                            if attempt + 1 < total_attempts:
                                self.wait_with_wifi_checks(min(1.0, self.retry_delay))
                                continue
                            self.emit('MORE_CENTRES_EXHAUSTED', 'Show more results finished after all retries.')
                            return False
                else:
                    self.guard()
                    check_service_errors()
                    ids = tuple(self.loc('centre_links').evaluate_all('(nodes)=>nodes.map(n=>n.id)'))
                    if advanced(ids, previous_ids):
                        return True
                    if self.retry_on_no_match:
                        if attempt + 1 < total_attempts:
                            self.wait_with_wifi_checks(min(1.0, self.retry_delay))
                            continue
                        self.emit('MORE_CENTRES_EXHAUSTED', 'Show more results finished after all retries.')
                        return False
                    return True

                if self.page.url == results_url:
                    self.guard()
                if not self.retry_on_no_match and (attempt or non_get_requested):
                    raise WorkflowStop('CONNECTION_INTERRUPTED', 'The connection interrupted pagination. Check the current results before continuing.')
                if non_get_requested and attempt + 1 >= total_attempts:
                    return False

                valid_interrupted = [req for req in interrupted if req is not None]
                navigation = next((request for request in reversed(valid_interrupted) if request.is_navigation_request()), None)
                # Use an explicit GET so refreshing an interrupted request cannot
                # resubmit the original search form.
                self.refresh_results_after_disconnect(navigation.url if navigation else results_url, check_service_errors)
                self.guard()
                self.wait_visible(self.loc('centre_links').first, timeout=5000)
                check_service_errors()
                self.emit('RESUMING', 'The connection is back and the results page has been refreshed.')
                ids = tuple(self.loc('centre_links').evaluate_all('(nodes)=>nodes.map(n=>n.id)'))
                if advanced(ids, previous_ids):
                    return True
                if not self.retry_on_no_match and (navigation or self.page.url != results_url):
                    raise WorkflowStop('PAGINATION_STALLED', 'The refreshed results did not advance to the next centre list.')
                interrupted.clear()
                if self.retry_on_no_match and attempt + 1 < total_attempts:
                    self.wait_with_wifi_checks(min(1.0, self.retry_delay))
            if self.retry_on_no_match:
                self.emit('MORE_CENTRES_EXHAUSTED', 'Show more results finished after all retries.')
            return False
        finally:
            for event, listener in listeners:
                self.page.remove_listener(event, listener)

    def refresh_results_after_disconnect(self, url, check_service_errors):
        self.emit('WAITING_FOR_CONNECTION', 'The browser lost its connection while loading more results. Waiting to refresh the results page.')
        deadline = time.monotonic() + CONNECTION_RECOVERY_SECONDS
        while (remaining := deadline - time.monotonic()) > 0:
            check_service_errors()
            if self.page.is_closed():
                raise WorkflowStop('BROWSER_CLOSED', 'The workflow browser was closed.')
            try:
                self.page.goto(url, wait_until='domcontentloaded', timeout=min(5000, remaining * 1000))
            except PlaywrightError as error:
                check_service_errors()
                if not (isinstance(error, PlaywrightTimeout) or any(code in str(error) for code in CONNECTION_ERRORS)):
                    raise
                self.page.wait_for_timeout(min(2000, max(0, (deadline - time.monotonic()) * 1000)))
            else:
                check_service_errors()
                return
        raise WorkflowStop('CONNECTION_INTERRUPTED', f'The results page could not reconnect within {CONNECTION_RECOVERY_SECONDS} seconds.')

    def calendar_month(self):
        month = self.page.locator('.BookingCalendar-currentMonth').filter(visible=True)
        year = self.page.locator('.BookingCalendar-currentYear').filter(visible=True)
        if not month.count() or not year.count():
            return None
        names = ['january','february','march','april','may','june','july','august','september','october','november','december']
        try:
            return (int(year.first.inner_text()), names.index(month.first.inner_text().strip().casefold()) + 1)
        except ValueError:
            raise WorkflowStop('UNSUPPORTED_CALENDAR', 'The displayed calendar month/year is not recognised. No month navigation attempted.') from None

    def calendar_view(self):
        """Return the current calendar state without relying on its colours.

        The service can offer both a normal Next month control and a Next
        available control.  The latter may jump over one or more calendar
        months, so a month alone is not a sufficient loop guard.
        """
        day_links = self.page.locator('.BookingCalendar a.BookingCalendar-dateLink[data-date]')
        values = day_links.evaluate_all('(nodes)=>nodes.map((node)=>node.dataset.date).filter(Boolean)')
        return self.calendar_month(), tuple(sorted(set(values)))

    @staticmethod
    def usable_navigation_control(control):
        classes = control.get_attribute('class') or ''
        return (control.get_attribute('aria-disabled') != 'true'
                and control.get_attribute('disabled') is None
                and not re.search(r'(?:^|\s)(?:disabled|is-disabled)(?:\s|$)', classes, re.I))

    def calendar_next_control(self, prefer_available=True):
        """Return one displayed, enabled calendar navigation control.

        Prefer Next available because it moves through dates the service says
        are bookable.  Fall back to the ordinary active Next month control for
        calendars that do not expose that control.
        """
        choices = [
            ('Next available', '.BookingCalendar-nav--next-avail'),
            ('Next month', '.BookingCalendar-nav--next.is-active'),
        ]
        if not prefer_available:
            choices.reverse()
        for label, selector in choices:
            controls = self.page.locator(selector).filter(visible=True)
            if controls.count() > 1:
                raise WorkflowStop('AMBIGUOUS_CONTROL', f'More than one visible {label} control was found. No calendar navigation attempted.')
            if controls.count() and self.usable_navigation_control(controls.first):
                return label, controls.first
        return None, None

    def wait_for_calendar_change(self, before):
        """Observe one calendar navigation; never click again while waiting."""
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.guard()
            current = self.calendar_view()
            if current != before:
                return current
            self.page.wait_for_timeout(250)
        return before

    def find_slots(self, centre):
        found, visited_days, visited_views = {}, set(), set()
        c = self.candidate
        advertised = self.advertised_dates.get(centre.centre_id) if c.selection_policy == 'centre_first' else None
        if advertised and not c.accepts_date(advertised):
            advertised = None
        self.guard()
        warning = ' '.join(self.page.locator('.warning-summary').all_text_contents())
        if re.search(r'we have searched all dates in this test centre', warning, re.I):
            self.emit('CENTRE_UNAVAILABLE', f'{centre.centre_name}: the service says all dates at this centre have been searched with no matching tests. No date-by-date resubmission attempted.')
            return []

        def inspect_slots(expected_day=None):
            if not self.calendar_matches(centre):
                raise WorkflowStop('CENTRE_MISMATCH', 'Calendar centre changed while inspecting appointment dates.')
            observed_day = False
            slots = self.loc('slots')
            for i in range(slots.count()):
                item = slots.nth(i)
                if not self.radio_visible(item) or not item.is_enabled():
                    continue
                value = item.get_attribute('value') or ''
                if not value.isdigit():
                    raise WorkflowStop('UNSUPPORTED_SLOT', 'Appointment timestamp format is not recognized.')
                instant = datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
                local_day = instant.astimezone(ZoneInfo('Europe/London')).date()
                if expected_day is not None and local_day != expected_day:
                    continue
                observed_day = True
                if c.accepts(instant):
                    found[value] = dict(epoch_ms=value, instant=instant, centre=centre, href=self.page.url,
                                        date_link=local_day.isoformat())
            return observed_day

        def matches():
            if c.selection_policy == 'centre_first':
                return list(found.values())
            return sorted(found.values(), key=lambda slot: slot['instant'])

        while True:
            self.guard()
            if not self.calendar_matches(centre):
                raise WorkflowStop('CENTRE_MISMATCH', 'Calendar centre changed while searching availability. No appointment selected.')
            view = self.calendar_view()
            month = view[0]
            if view in visited_views:
                raise WorkflowStop('UNSUPPORTED_CALENDAR', 'Calendar returned to an already inspected availability view. No repeated search attempted.')
            visited_views.add(view)
            if month is not None:
                self.emit('CALENDAR_MONTH', f'{centre.centre_name}: displayed month {month[0]:04d}-{month[1]:02d}.')
                if month > (c.date_to.year, c.date_to.month):
                    self.emit('DATE_OUTSIDE_RANGE', f'{centre.centre_name}: the displayed month is after date_to {c.date_to.isoformat()}; no slot selected.')
                    break
            # Click the advertised available day before accepting any slots
            # initially displayed for a different day on this calendar.
            prefer_advertised = advertised and advertised not in visited_days and (month is None or month == (advertised.year, advertised.month))
            if not prefer_advertised:
                inspect_slots()
            if found and c.selection_policy == 'centre_first':
                return matches()
            # Visit each bookable date once in ascending order. The supplied DOM
            # can contain several months; never click a hidden future-month day.
            days = self.page.locator('td.BookingCalendar-date--bookable a.BookingCalendar-dateLink[data-date],td.BookingCalendar-date--available a.BookingCalendar-dateLink[data-date]')
            dates = set()
            for value in days.evaluate_all('(nodes)=>nodes.map(n=>n.dataset.date)'):
                try:
                    day = datetime.fromisoformat(value).date()
                except (ValueError, TypeError):
                    continue
                if c.accepts_date(day) and (month is None or (day.year, day.month) == month):
                    dates.add(day)
            weekday_matches = sum(not c.allowed_weekdays or WEEKDAYS[day.weekday()] in c.allowed_weekdays for day in dates)
            scope = 'in the supplied range'
            self.emit('CALENDAR_DATES', f'{centre.centre_name}: {len(dates)} bookable date(s) {scope} on this calendar; '
                      f'{weekday_matches} pass the weekday filter. Slots must also match the UK time window.')
            for day in sorted(dates - visited_days, key=lambda day: (day != advertised, day)):
                visited_days.add(day)
                if c.allowed_weekdays and WEEKDAYS[day.weekday()] not in c.allowed_weekdays:
                    continue
                self.guard()
                self.emit('SEARCHING_DATES', f'{centre.centre_name}: checking eligible available day {day.isoformat()}.')
                self.page.locator(f'a.BookingCalendar-dateLink[data-date="{day.isoformat()}"]').click()
                deadline = time.monotonic() + 5
                while True:
                    self.guard()
                    # Old slots may remain visible during an AJAX date change.
                    # Only slots whose UK date matches the clicked day count.
                    if inspect_slots(day) or time.monotonic() >= deadline:
                        break
                    self.page.wait_for_timeout(250)
                if found and c.selection_policy == 'centre_first':
                    return matches()
            # All earlier days in this displayed month have been inspected.
            # Later months cannot improve this centre's earliest matching slot.
            if found:
                return matches()
            if month is None or month >= (c.date_to.year, c.date_to.month):
                break
            navigation, next_control = self.calendar_next_control()
            if next_control is None:
                break
            self.emit('SEARCHING_DATES', f'{centre.centre_name}: no selected match yet; advancing using the displayed {navigation} control.')
            self.click_next(next_control)
            changed_view = self.wait_for_calendar_change(view)
            if changed_view == view and navigation == 'Next available':
                # A separate, displayed Next month control is a distinct
                # operation.  Try it once rather than repeating a stale Next
                # available click; this preserves bounded navigation.
                fallback_name, fallback = self.calendar_next_control(prefer_available=False)
                if fallback is not None and fallback_name == 'Next month':
                    self.emit('SEARCHING_DATES', f'{centre.centre_name}: Next available did not change the calendar; trying the displayed Next month control once.')
                    self.click_next(fallback)
                    changed_view = self.wait_for_calendar_change(view)
            if changed_view == view:
                raise WorkflowStop('UNSUPPORTED_CALENDAR', f'The displayed {navigation} control did not change the calendar. No repeated clicks or wider search attempted.')
        return matches()

    def fill_candidate(self):
        c = self.candidate
        fields = self.s['candidate_fields']
        for key, selector in fields.items():
            field = self.page.locator(selector)
            if field.count() != 1 or not field.is_visible():
                raise WorkflowStop('UNSUPPORTED_FIELDS', f'Candidate field {key} is missing, hidden or ambiguous. No payment navigation.')
        for key, selector in fields.items():
            field = self.page.locator(selector)
            value = c.email if key == 'confirm_email' else getattr(c, key)
            if key == 'title':
                field.select_option(label=value)
                expect(field.locator('option:checked')).to_have_text(value)
            else:
                self.fill(field, value, key)
        house = self.page.locator('#details-house')
        if c.house_name_or_number and house.is_visible():
            self.fill(house, c.house_name_or_number, 'house_name_or_number')
        if not self.loc('candidate_form').evaluate('(form)=>form.checkValidity()'):
            raise WorkflowStop('VALIDATION_FAILED', 'Candidate form has validation errors. No payment navigation.')
