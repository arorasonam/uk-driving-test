# Excel driving-test flow automation

## Candidate centre priority

All selected dates must fall within the candidate's inclusive `date_from` to `date_to` range, including when `any_available_date` is Yes. This supersedes the older description of that field below.

For non-demo runs, add a `centres` (or `centers`) column to Candidates and enter centre names in priority order, separated by commas, for example `Goodmayes, Hornchurch`. The first name has highest priority. Each row needs at least one name. A missing, duplicate, unknown, ambiguous or disabled name stops that row with a validation error. Existing `preferred_centre_id` and `additional_centre_ids` values are ignored for queued candidates.

The online Centres sheet is no longer read. Keep `input/Driving_Test_Centres.xlsx` with the project: it is a local reference used to resolve names and verify website results. Local demo continues to use its fictional Brentwood preferences. These instructions supersede older references below to priority in the online Centres sheet.

Website mode checks candidates in sheet order. After a `NO_MATCH`, the row is marked Failed with the reason and the next pending candidate starts in the same debug tab. Subsequent candidates must manually confirm their declaration. The queue stops on payment handover, search limits, blocks, expired sessions and other workflow errors; no payment is submitted. Automatic repeated searches are disabled.

This is a separate Python project. It reads the supplied candidate/centre inputs and automates the **synced HTML page flow** through candidate details, then stops on the payment page by default. It does not use the earlier application's server, database or extension.

The default mode starts its own loopback server and uses sanitized copies of the supplied HTML. Form IDs and names are preserved. Original analytics, queue/security scripts, external links and captured candidate values are removed. Local navigation and date-selection behaviour are supplied by `fixtures/fixture.js`, which is never injected into a website run.

## Read your Google Sheets (start here)

Run these commands from `excel-driving-test-automation` to read the candidates and centres shared through Google Drive and test the saved HTML:

```sh
cd "/Users/armankamra/Documents/ChatGPT/UK Driving Test Bot/excel-driving-test-automation"
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run.py --input-source google --validate-only
# Local Mode
.venv/bin/python run.py --mode local --input-source google
# Website Mode
.venv/bin/python run.py --mode website --input-source google --base-url https://www.gov.uk/book-driving-test
# Chrome
.venv/bin/python run.py --mode website --input-source google --channel chrome --base-url "https://driverpracticaltest.dvsa.gov.uk/application"

# with auto accept checkbox for agree and continue:
.venv/bin/python run.py --mode website --input-source google --connect-url http://127.0.0.1:9222 --accept-learner-declaration --manual-timeout 600 --stop-at payment
```

Use the Python executable for the environment you created: `.venv/bin/python` when `.venv` is inside this project, or `../.venv/bin/python` when it is in the parent folder. Both locations may exist. If `.venv/bin/python` is missing, the Google Sheets run using the parent environment is:

```sh
../.venv/bin/python run.py --mode local --input-source google
```

**Do not add `--demo` when you want your Google candidate details.** Demo mode deliberately substitutes fictional values such as `Example`, `10 Example Road`, and `alex.example@example.com`, even if Google is selected as the input source. Seeing those values means the fictional demo was requested; it does not verify your Google candidate data.

The terminal identifies the source at startup. A normal Google run prints `Input source: Google Sheets (authenticated service-account API).` Links are configured in `config/google_sheets.json`; authentication uses `config/service-account.json`.

`--mode local` selects the saved HTML; it does not select local Excel. `--input-source google` selects Google Sheets independently. The default input source, when omitted, is the local files. No `--candidate-id` is needed: Pending rows are processed in sheet order.

Your current Chelmsford / 15 January 2027 preference has no matching appointment in the saved HTML. A Google-backed local run can therefore stop with `NO_MATCH` before candidate details. This is separate from which source is read; it does not switch to fictional values or widen your preferences.

## Optional local inputs and fictional demo

To use the local workbooks under `input/`:

```sh
.venv/bin/python run.py --mode local --input-source local
```

For a fictional demonstration that leaves candidate statuses unchanged:

```sh
.venv/bin/python run.py --demo
```

The remaining `.venv/bin/python` examples assume a virtual environment created **inside this project**, as described below. If you use the parent environment, replace that executable with `../.venv/bin/python`. On Windows, the corresponding parent-folder executable is `..\.venv\Scripts\python.exe`.

If `run.py` rejects `--input-source`, check that you are in this project folder and using the updated project files. Verify the available options with `.venv/bin/python run.py --help`.

## Standalone installation on Mac

Open Terminal in this project folder. Python 3.11 or newer is recommended.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python run.py --input-source google --validate-only
```

macOS dependencies pin Playwright 1.56.0, previously tested on macOS 13. This is a legacy compatibility choice. Use a supported, patched OS/browser for future production validation.

## Standalone installation on Windows

Open PowerShell in this project folder:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe run.py --input-source google --validate-only
```

No virtual-environment activation or execution-policy change is required. If Chrome is already installed, add `--channel chrome` to the run command. For installed Edge use `--channel msedge`. Browser-channel compatibility must be checked on the target computer.

The browser is visible by default. It fills the flow, clicks `Next: payment details`, and remains open on the payment page. It does not fill or submit payment details. Press Enter **in the terminal** to close that candidate's browser and release its local licence lock. Closing the browser ends its session.

## What the explicit demo does

Ordinary execution reads enabled rows from your workbook. The current candidate workbook contains the supplied enabled candidate; `--demo` always replaces candidate values in memory with a fictional profile.

`--demo` loads the workbook schema but uses a completely fictional in-memory candidate and overrides preferences to the **one appointment actually captured in the HTML**:

- Centre: Brentwood (London).
- Date: 27 April 2027.
- Time: 09:07 UK local time (08:07 UTC).
- Accepted demo window: 09:00–10:00, Tuesday.

It does not modify the input workbooks or search the official service. These overrides are printed and recorded as a demo. They must not be confused with successful processing of a real candidate's January preferences.

The archive's original `flow.js` sends some centre links to a calendar for another centre. This project's local adapter corrects centre routing. It only offers the captured appointment for Brentwood; it does not manufacture appointments for Chelmsford or the other centres. The saved calendar contains several months; the local adapter exposes the month containing the captured appointment and preserves its actual date/time.

The centre-search screens are recorded result sets, not a geographic search engine. The local adapter chooses the Chelmsford snapshot for that search term and the captured nearby-centre results for other terms. The 320-row Excel registry does not provide HTML calendars for 320 centres. Only nine centre-result records and one appointment exist in the supplied pages.

### Test Show more and connection recovery locally

Open `start-local-demo.command` on macOS or `start-local-demo.bat` on Windows and click **Start** with **Local demo: Show more recovery** selected. The demo uses these four lists.

| List | Centres | Saved availability |
| --- | --- | --- |
| 1 | Hornchurch, Goodmayes | No dates |
| 2 | Erith, Wanstead | No dates |
| 3 | Belvedere, Loughton | No dates |
| 4 | Chingford, Brentwood | Brentwood only, 27 April 2027 at 09:07 UK time |

To test an actual switch on macOS, enter the exact name of another saved network in **Saved Wi-Fi network** before clicking **Start**. On list 2, the demo automatically asks macOS to join the named network through the sibling `wifi-switch-test/wifi_switch.py` helper. If the Mac is already on that network, the helper confirms it without rejoining. After macOS confirms the connection, the demo refreshes list 2 and continues with **Show more results** in the same tab. If macOS cannot confirm the switch, the dialog lets you reconnect in the system menu and continue manually.

Leave the network field blank to switch manually from your system menu and click **Continue after Wi-Fi switch**. The localhost fixture simulates one failed request for list 3 so you can see `WAITING_FOR_CONNECTION` and `RESUMING` before the script refreshes and continues to list 4.

Run this command from the project folder to open the same demo in your browser. Omit `--pause-for-wifi` to run the simulation automatically.

```bash
.venv/bin/python run.py --demo-show-more --pause-for-wifi
```

On macOS, add `--demo-wifi-network "Saved network name"` to switch automatically on list 2.

The demo uses fictional candidate data and skips Telegram.

## Run using your Excel rows

1. Edit copies under `input/`.
2. In `Driving_Test_Candidates.xlsx`, fill a candidate row, set `enabled` to `Yes`, and keep the exact headers. Use fictional candidate data for local testing.
3. Link centre preferences using `centre_id` from `Driving_Test_Centres.xlsx`.
4. Run without `--demo`:

```sh
.venv/bin/python run.py
```

No candidate-ID argument is needed. Up to 1000 rows are read in sheet order; only blank/Pending statuses are picked. `candidate_id` is optional (an internal row reference is generated); `enabled` is optional and defaults to Yes. Existing enabled=No rows are skipped. Each row is validated before its form is opened; invalid rows become Failed with the field error and processing continues. For local saved-page success, preferences must include the captured Brentwood appointment. January-only preferences produce `NO_MATCH`; the script never widens them automatically.

Custom workbook paths:

```sh
.venv/bin/python run.py --centres /path/to/centres.xlsx --candidates /path/to/candidates.xlsx
```

## Use the shared Google Sheets

Your two sharing links are saved in `config/google_sheets.json`. Local Excel files remain the default. `--input-source google` uses authenticated Google Sheets API access for current data and Status/Error updates. Credentials default to `config/service-account.json`; override with `--google-credentials /private/path/key.json`. Install the updated requirements first. Enable Google Sheets API in the service-account project; share Candidates with its email as Editor and Centres as Viewer. Credentials are excluded from Git and the project ZIP.

Single-tab Google workbooks can retain `Sheet1`; otherwise name the intended tabs `Centres` and `Candidates`. The supplied name-only centre list is supported: exact names, or unique names before a trailing parenthetical qualifier (Brentwood → Brentwood (London)), are enriched from the included verified local registry. Ambiguous or unmatched names stop input loading. Candidate centre keys must match that registry (Chelmsford is `gb-chelmsford`). Candidate IDs and enabled columns are optional. Preserve the remaining form-data headers and store licence/phone/postcode as text, including leading zeroes. Use actual date cells, ISO dates, or DD/MM/YYYY text for date_from/date_to; blank dates are invalid. Formatting and colours are not required.

Prepare Status/Error columns and default blank statuses to Pending without opening a browser:

```sh
.venv/bin/python run.py --input-source google --prepare-queue
```

Validate the shared inputs without opening a browser:

```sh
.venv/bin/python run.py --input-source google --validate-only
```

Run the saved local HTML using the shared candidate:

```sh
.venv/bin/python run.py --mode local --input-source google
```

Unverified official website mode using the shared candidate:

```sh
.venv/bin/python run.py --mode website --base-url https://www.gov.uk/book-driving-test --input-source google
```

On Windows replace `.venv/bin/python` with `.\.venv\Scripts\python.exe`. To return to local Excel files, omit `--input-source google` or use `--input-source local`.

Update the links in `config/google_sheets.json`, or override with `--centres-url "SHARING_LINK" --candidates-url "SHARING_LINK"` together with `--input-source google`. `--demo` still uses fictional candidate values even when Google is the input source; omit it to use the selected real candidate.

Ordinary Google runs use the authenticated API and do not require public sharing. They update only the queue metadata cells. Read/write failures stop processing; there is no fallback to stale local input. Explicit Google `--demo` retains the earlier anonymous XLSX download path for full-schema workbooks and never writes real statuses. It still needs public download access and the original workbook schema; use the default local `--demo` for the supplied simplified Sheets.

## Status and error handling

| Status      | Meaning                                                                                                                                                   |
| ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Pending     | Default for blank candidate statuses; eligible for processing.                                                                                            |
| In Progress | Row picked; also retained after successful form filling while Telegram notification is pending.                                                           |
| Completed   | Set only after the payment notification is accepted by Telegram for all configured recipients. This does not confirm payment or booking. |
| Failed      | Validation, form, selection or notification failed. Error contains the actual failure reason, with personal values redacted from browser exception text.  |

Only Pending rows run, from top to bottom. A new run clears Error on claim. Reset Failed to Pending manually to retry; In Progress and Completed rows are skipped. A crash can leave In Progress: close the old browser and inspect the report before resetting the row. There is no automatic lease expiry or retry. A successful form fill is not a confirmed booking. The separate workflow status remains in the local JSON report; notification-pending results are recorded explicitly.

Local Excel runs use the same Status/Error queue and save cells in the local workbook. `--validate-only` does not write statuses, and `--demo` never writes them. To prepare a local workbook without a browser use `--prepare-queue`. Keep Excel closed while the script saves updates.

Use **one worker for each candidate sheet**. Sheets API read/write operations do not provide an atomic distributed claim. Local SQLite protects licences on the same computer, but these sheet statuses alone cannot prevent a simultaneous claim on different computers. A shared transactional coordinator is required before multi-machine deployment. Inputs must not be edited during an active run; moved rows are reidentified by licence and changed profiles/statuses are rejected. Keep one row per licence.

## Flow and stopping point

1. Choose car test.
2. Pass the separate **fictional local declaration**, then fill licence details and extended-test/special-requirement choices.
3. Continue through date guidance; fill preferred date and optional instructor reference.
4. Search by the Excel location. Inspect centre results and bounded pagination. Match exact normalized names and verify a captured DVSA ID where available.
5. Inspect the chosen centre's calendar. Apply inclusive date/time and weekday filters in `Europe/London`. Click an available date and time, then acknowledge the selection warning.
6. Fill and validate candidate title, names, all address lines, town/county, postcode, email/confirmation and phone.

The default fills and validates candidate details, clicks **Next: payment details**, verifies the payment page, and stops there. No payment fields are filled and no payment is submitted:

```sh
.venv/bin/python run.py --demo
```

To keep the earlier stopping point, before clicking `Next: payment details`:

```sh
.venv/bin/python run.py --demo --stop-at candidate
```

The local payment page is a sanitized copy of the supplied `Card details.html`, with its original form IDs and local CSS. Payment fields remain empty, captured summary values and scripts are removed, and submit controls are disabled. A local submit blocker prevents payment submission. No run is reported as booked. Success statuses are `CANDIDATE_DETAILS_COMPLETE` or `PAYMENT_HANDOVER`.

To refresh that local preview from another saved copy:

```sh
.venv/bin/python tools/import_payment_page.py "/path/to/Card details.html"
```

## Inspect the local HTML manually

```sh
.venv/bin/python run.py --serve-only --port 8765
```

Open http://127.0.0.1:8765/ in a browser on the same computer. Use Ctrl+C in Terminal to stop the server. This is separate from the earlier application at port 8000.

To automate an already running loopback instance:

```sh
.venv/bin/python run.py --demo --base-url http://127.0.0.1:8765/
```

## Recovery, reports and privacy

- Local mode blocks all external browser requests and WebSockets. The fixture server makes no outbound requests.
- Workbook import rejects formulas, duplicate enabled licences, unknown/disabled centres, invalid bounds and inconsistent conditional choices.
- One active licence is enforced **on this computer** by SQLite and a keyed licence fingerprint. This does not coordinate different computers. A shared coordinator is needed for deployment across machines.
- Normal browser closure releases the lock. After a crash, close the old browser before explicitly clearing its stale run: `python run.py --unlock RUN_ID`.
- Reports are written to `results/<run-id>/report.json`. They include candidate ID, states, selection and mode, but no raw licence, address, email, phone or CAPTCHA tokens.
- Optional `--screenshot` saves `page-private.png`, which may contain personal data. Screenshots are off by default. Keep completed Excel files, browser sessions and screenshots private.
- Launch mode uses a temporary browser context; attach mode retains the existing context. Cookies are not exported or migrated to another device. Payment handover must use that same open session.
- A selected-time window is conservatively treated as 15 minutes from selection, based on the supplied flow. This is not proof of a server-side hold. No appointment is actually held in the local fixture.

## Website configuration for later validation

The page selectors are centralized in `config/selectors.json`. Excel validation, centre ranking, form filling and UK-time filtering are shared between modes. Local navigation code is kept separate.

**Website mode is implemented as a future validation entry point and has not been tested against current DVSA booking forms. Matching DOM IDs does not guarantee matching server behaviour.** Live form branches, queues, security controls, dynamic calendars and session semantics must be validated separately through a permitted access route. DVSA restricts unofficial automated appointment searching and booking: https://readytopass.campaign.gov.uk/unofficial-driving-test-booking-apps-and-scams/

When a permitted live test is established, the configuration entry point is:

```sh
.venv/bin/python run.py --mode website --base-url https://www.gov.uk/book-driving-test
```

This is not required for local testing. Example profiles and headless mode are rejected in website mode. CAPTCHA challenges require manual completion in the same browser. Learner declarations use manual confirmation by default, with an explicit self-service option described below. Blocks and search limits stop the run. There is no CAPTCHA solver, IP rotation, stealth, repeated availability polling or payment submission.

Use `--pause-local-declaration` to test manual intervention in local mode and `--manual-timeout 300` to adjust the waiting period. The script verifies the next expected page after intervention instead of blindly replaying completed actions.

For the first session-reuse trial, allow ten minutes for manual CAPTCHA/declaration handling:

```sh
.venv/bin/python run.py --mode website --input-source google --connect-url http://127.0.0.1:9222 --manual-timeout 600 --stop-at payment
```

By default, the learner must read the declaration and tick its checkbox in the original tab. The bot then clicks Agree and continue once, with the usual 3-second pause. Without the explicit self-service option, it never ticks the live declaration itself; manual button clicks remain supported. The bot resumes when a unique visible licence input matches the captured ID or `name="driverLicenceNumber"`. While paused, declaration diagnostics appear every 15 seconds without logging field values. If the next screen is not recognised, the Error column/report distinguishes a missing licence field from a declaration still on screen. Blocks, expired sessions and an extra DVSA tab stop the run. The selector fallback and local tests do not establish that the client's current live page matches; if it still pauses, inspect the diagnostic and provide a redacted screenshot or updated page capture.

During manual navigation, a temporarily missing page body produces a loading diagnostic and observation continues within `--manual-timeout`; a short page-read timeout does not terminate the run. If the full manual timeout expires, the result is USER_ACTION_REQUIRED. Other page reads use the configured browser action timeout. No navigation or form submission is repeated automatically. After a failed run, return the tab to the initial test-type choices and reset the selected candidate row to Pending before attaching again.

The current OPENING line must include `Build: 2026-11-20.6`. From the project folder, verify the imported file with `.venv/bin/python -c "import testflow.automation as a; print(a.__file__); print(a.WORKFLOW_BUILD)"`. If that marker is absent or the constant cannot be imported, the client is running an older copy; replace `testflow/automation.py` in the printed project path and start a new process.

Expected trial sequence: Pending → In Progress → manual declaration/CAPTCHA if present → automatic licence/date/centre/slot/candidate steps → payment page with blank card fields. Payment handover is not a confirmed booking. With Telegram enabled, successful message acceptance marks Completed; without it, handover stays In Progress pending notification. This build provides no security or CAPTCHA bypass.

### Attach to a debugging-enabled Chrome window

On macOS, start a dedicated Chrome profile from Terminal:

```sh
open -na "Google Chrome" --args --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --user-data-dir="$HOME/dvsa-chrome-debug"
```

Check `http://127.0.0.1:9222/json/version` for `webSocketDebuggerUrl`. In that Chrome window, manually open `https://driverpracticaltest.dvsa.gov.uk/application` and leave exactly one DVSA tab on the initial test-type choices. Then run:

```sh
.venv/bin/python run.py --mode website --input-source google --connect-url http://127.0.0.1:9222
```

Attach mode reuses the existing tab/context without reloading the page, processes only the first Pending row, and leaves Chrome open afterward. It does not resume later form steps. `--channel` and `--base-url` do not change the attached browser or its tab. `--close` is rejected. Failed connections do not launch a fallback browser. Keep the debugging endpoint local; do not forward the port. Existing sessions can still be blocked by DVSA; this feature does not bypass CAPTCHA or Error 15. A failed run sets the selected row to Failed with the actual error; reset it to Pending only when ready for a new attempt.

## Developer checks

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests -q
.venv/bin/python run.py --demo --headless --close
.venv/bin/python run.py --demo --headless --close --stop-at payment
```

The test suite uses only the local HTML. It checks actual DOM field values, selection filtering, pagination/fallbacks, conditional fields, local locks, input validation and intervention states. No test contacts DVSA.

To rebuild sanitized fixtures from a new supplied archive:

```sh
.venv/bin/python tools/import_snapshot.py /path/to/driving-test-flow.zip
```

Review new form selectors and captured-calendar limitations after each import. The original archive is not included in the distributable.

Page content is from the user-supplied GOV.UK/DVSA snapshots, © Crown copyright, under the Open Government Licence v3.0 where stated in those pages: https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/

If DVSA returns “You can’t book a test for this category”, the workflow stops with `ONLINE_ACCESS_RESTRICTED` and records the message in Error. DVSA lists this message in its online-access suspension guidance: https://www.gov.uk/guidance/driving-test-booking-if-your-online-access-is-suspended . The learner must contact DVSA to confirm the restriction or request a review; the bot does not retry or switch categories.

Default mode automatically clicks Agree and continue after the learner personally ticks the declaration checkbox. A CONTINUING event records the single button attempt; RESUMING confirms the licence screen. Automating the checkbox as well requires the explicit option below.

### Automate the learner declaration for your own booking

The declaration states that you are the learner taking the test. If the first Pending row is your own candidate record and you authorise that declaration, add the explicit option below:

```sh
.venv/bin/python run.py --mode website --input-source google --connect-url http://127.0.0.1:9222 --accept-learner-declaration --manual-timeout 600 --stop-at payment
```

`--accept-learner-declaration` automatically ticks the checkbox and clicks Agree and continue, so the form flow runs through to the blank payment page without a declaration pause. It processes only one Pending row per invocation. Do not use this option to assert that you are another candidate. Omitting the option retains the manual checkbox plus automatic Continue behavior. CAPTCHA still requires manual completion. Security restrictions stop the workflow. No card details are filled or payment submitted, and payment handover does not establish a confirmed booking.

The current build requires `testflow/cli.py`, `testflow/automation.py` and `testflow/models.py` on the client. No dependency changes are required.

### Search later dates within the supplied range

Build `2026-11-19.6` checks subsequent bookable calendar dates and advances the displayed calendar using its active Next month control when necessary. Dates are inspected in order, once per centre, within the inclusive `date_from` / `date_to` bounds. The first accepted visible slot is used immediately with `selection_policy=centre_first` (also the default when that field is omitted). An explicitly configured `earliest` policy still compares the earliest matching slot across approved centres.

`allowed_weekdays` is optional. Leave its candidate cell blank, or remove the whole column, to accept any weekday. A populated list continues to restrict days. Existing `time_from` / `time_to` limits remain in force; this change does not widen the time window.

If a centre has no match, the bot checks the next approved centre. When the supplied range is exhausted or no further calendar is offered, it reports NO_MATCH; it does not extend `date_to`, refresh repeatedly, or restart the search indefinitely. If DVSA says all dates at a centre have already been searched, submitting the same search for another preferred day is not attempted. A nonadvancing calendar control stops with UNSUPPORTED_CALENDAR rather than repeated clicks. Search limits, CAPTCHA/manual intervention and security restrictions retain their existing handling.

No sheet edits, dependency installation or command change is needed. For a client already on build 2026-11-19.5, replace `testflow/automation.py` and `testflow/models.py`. Local tests cover later-day matches, next-month matches, range boundaries, first-match stopping, more than 60 DOM date entries and a nonadvancing Next month control. Live date-navigation behavior still needs verification against the permitted current website flow.

### Diagnose NO_MATCH results

Build `2026-11-19.7` prints SEARCH_PREFERENCES, CENTRES_MATCHED, CALENDAR_MONTH and CALENDAR_DATES without candidate personal details. NO_APPROVED_CENTRE means no displayed result matched the approved centre list; the bot no longer reports that as appointment unavailability. CENTRE_UNAVAILABLE means DVSA explicitly says it searched all dates for that centre. DATE_OUTSIDE_RANGE identifies a displayed month after date_to. CALENDAR_DATES shows how many bookable dates pass the range and weekday filters; the configured UK time window still applies. A STEP_COMPLETE message alone in older builds did not establish that a centre calendar had been checked.

If weekday restrictions are unwanted, clear the allowed_weekdays cell before starting a new run. If the command omits --accept-learner-declaration, the checkbox remains manual by design. Do not repeatedly reset Failed rows until the diagnostic is understood. A client already on build 2026-11-19.6 only needs testflow/automation.py replaced for these diagnostic changes.

### Postcode search without a preferred centre

Notification runs immediately after payment-page verification, before an operator prompt or browser cleanup. The attached Chrome session stays open for manual payment. The Sheet becomes Completed only after Telegram accepts `sendMessage` and returns a message ID for every configured private recipient. This means messages accepted, not read by recipients or booking paid. A candidate-only stop never sends a payment notification or marks Completed. Missing/disabled Telegram config retains In Progress; a rejected/uncertain send marks Failed with a sanitized Error and no automatic resend.

Build `2026-11-20.5` adds `selected_centre`, `selected_date` (YYYY-MM-DD), and `selected_time_uk` (HH:MM, Europe/London including daylight saving) to candidate queue outputs. These are metadata, excluded from candidate input validation. When a run returns an observed slot selection, its details are saved on the same candidate row, located by licence. They describe the selected slot, not a confirmed booking. A new claim clears any previous selection to avoid showing stale values. Successful payment/candidate handover still remains In Progress pending notification. Local Excel and authenticated Google Sheets use the same write path. New headers are prepared automatically; they have also been added to the live Candidates Sheet without filling any past results. Clients already on `.4` must replace `testflow/queue.py` and `testflow/automation.py` before running with these columns. The command is unchanged.

Build `2026-11-23.2` defines `any_available_date` precisely: `date_from` is always entered as the initial DVSA search date. Set `any_available_date` to `Yes` only when the first available future date on an approved centre's calendar may be selected after that search. `No` or blank keeps final calendar selection within the inclusive `date_from` / `date_to` range. Time and weekday limits still apply in either case. Replace `testflow/automation.py` on existing clients; the command and Sheet columns are unchanged.

Build `2026-11-20.3`: with the default `centre_first` policy, read the date in **available tests around DD/MM/YYYY**, prioritise that bookable day on the displayed calendar, click it, then choose the first displayed matching time loaded for that day. The candidate's date/time and populated weekday limits still apply. If the advertised day is no longer bookable or has no matching time, continue checking eligible calendar days. The explicit `earliest` policy retains chronological ranking. Clients on `.2` only need the updated `testflow/automation.py`; the command is unchanged.

Build `2026-11-20.2` also recognises the visible **Show more results** button/link when its ID differs from the saved capture. It reads **No tests found on any date** from the centre link, including when that message is part of the heading. A repeated or unchanged list stops instead of clicking again. Clients already on `2026-11-20.1` only need to replace `testflow/automation.py` for this update; the command is unchanged.

Build `2026-11-20.1` accepts a full postcode or postcode district such as `SS14`, `RM8` or `RM10` in `search_location`. Leave `preferred_centre_id` and `additional_centre_ids` blank to select from returned centres that are enabled in the approved Centres input. If `search_location` is blank or its column is omitted, the candidate's address `postcode` is used for searching. The address postcode itself is still used in the candidate form and is not replaced by the search district.

With no explicit centre keys, results are checked in the service's displayed order. A promising approved result is opened and its actual dates and times are verified. With the default `centre_first` policy, the first matching slot is used immediately. Within one search, the bot checks each new batch reached through **Show more results**, including when the only approved centre first reports no dates. If a later batch shows availability for that centre, it checks the newly displayed offer. Duplicate availability hints are skipped. Both same-URL AJAX updates and replacement pages are supported. A missing or disabled **Show more results** control ends pagination, and a stalled or repeated results page stops with `PAGINATION_STALLED`. Explicit centre priorities remain in effect.

The approved Centres input remains the boundary: leaving the preferred centre blank does not authorise every nearby centre. Add a centre to the approved list if it should be selectable. Dates must still be supplied using `date_from` and `date_to`. Blank time limits accept any time of day, blank weekdays accept any day, and a blank selection policy defaults to centre_first. Populated time/weekday filters continue to apply. No date range is widened and no CAPTCHA/security bypass or payment submission is added.

Before running, format phone_number as plain text and re-enter the full number including its leading zero. Formatting an already numeric value does not restore a lost zero. To check inputs without starting a browser or changing statuses:

```sh
.venv/bin/python run.py --input-source google --validate-only
```

For a client already on the previous build, replace `testflow/automation.py`, `testflow/models.py` and `testflow/excel.py`. The existing run command and dependencies are unchanged. Local tests cover postcode input, omitted centre keys, first-page selection, Show more, same-URL result replacement, no-match calendars, approved-list boundaries, stalled pagination, the complete postcode flow to blank payment, and preservation of explicit-centre behavior. Live postcode results and session navigation still need verification on the client system.

### Telegram payment notification: first-time setup

Update the client project from the latest ZIP, preserving its private `config/service-account.json`. For a client already on `.5`, runtime changes are `testflow/telegram.py` (new), `testflow/queue.py`, `testflow/cli.py`, `testflow/automation.py`, and `config/telegram.example.json` (new). Also copy the updated `.gitignore` and `tools/package_project.py` to exclude the Telegram secret from Git and shared ZIPs. Existing dependencies already provide requests through google-auth; no additional package is needed.

1. In Telegram, open the official [@BotFather](https://t.me/BotFather), send `/newbot`, and follow its name/username prompts. Copy the bot token into a private local file, never into the Sheet or this chat. See [Telegram's bot creation guide](https://core.telegram.org/bots/features#botfather).
2. On the computer running the bot, copy `config/telegram.example.json` to `config/telegram.json`. Fill `bot_token`, leave `enabled` false and `chat_ids` empty for setup. This private file is excluded from Git and generated ZIPs. On macOS/Linux, restrict it with `chmod 600 config/telegram.json`.
3. On the intended recipient's Telegram account, open your newly created bot and press **Start**. Bots use a chat ID, not a phone number. This authorizes the recipient chat for messages.
4. From the project folder, run this read-only discovery command; it prints private chat IDs only, never the token:

```sh
.venv/bin/python -m testflow.telegram --show-chat-id
```

5. Put all intended recipients' IDs in `chat_ids` as quoted strings, in the desired order, and set `enabled` to true. Every recipient must press Start in the bot. Use each ID only once:

```json
{
  "enabled": true,
  "bot_token": "PASTE_YOUR_BOT_TOKEN_HERE",
  "chat_ids": ["FIRST_PRIVATE_CHAT_ID", "SECOND_PRIVATE_CHAT_ID"]
}
```

The existing single `"chat_id": "..."` format continues to work. Use either `chat_id` or `chat_ids`, not both. Never put phone numbers in place of chat IDs.

6. Send one explicit test message, containing no candidate details:

```sh
.venv/bin/python -m testflow.telegram --test
```

7. Use the normal payment-handover command. No Telegram flag is required because the default private config path is loaded automatically:

```sh
.venv/bin/python run.py --mode website --input-source google --connect-url http://127.0.0.1:9222 --accept-learner-declaration --manual-timeout 600 --stop-at payment
```

On Windows, replace `.venv/bin/python` with `.venv\Scripts\python.exe` in these commands. All configured private recipients receive each row's message. The message includes licence number, the title/name from the candidate input, selected centre, selected date, and UK time (GMT/BST), plus an instruction to complete payment in the same browser on the running computer. Only add recipients authorised to receive these details. No session link, cookies or payment details are sent. Attached Chrome remains open; do not close it until payment is complete. When Telegram is enabled, local demo mode also sends a clearly labelled test notification with fictional data at the payment page. A demo never updates candidate status. Use `--test` to check Telegram independently.

Telegram acceptance is a send confirmation, not a read receipt. API documentation: [sendMessage](https://core.telegram.org/bots/api#sendmessage). The row becomes Completed only when all recipients' sends are accepted. A partial failure marks it Failed; the local report's `telegram_deliveries` identifies each result by its 1-based position in `chat_ids` (the index, not the chat ID) and records accepted message IDs. Timeouts can leave delivery uncertain. Check each recipient chat and the report before any manual retry; there is no automatic retry and earlier recipients may already have received the message. If the Sheet update fails after a send, inspect the report before deciding what to do. Never rerun the booking flow merely to resend a notification for an already open payment session.
## Local preparation dashboard

Double-click `start-local-demo.command` on macOS or `start-local-demo.bat` on Windows to open the launcher with **Local demo: Show more recovery** selected. The launcher needs the project environment, Python Tkinter support, and Google Chrome. Click **Start** to run the selected demo or **Stop** to end it.

On macOS, copy **Driving Test Local Demo.app** to the Desktop and double-click it to open the launcher without Terminal. It finds the project at the default Documents location or asks you to select the project folder, then remembers that location. This unsigned app is a launcher rather than a standalone installer: the Mac must also have the project and its own working `.venv` environment. macOS may ask you to allow the app to open or access the project folder.

The launcher also offers **Local demo** and **Website (Google Sheets)**. On macOS, website mode opens Chrome with the `dvsa-chrome-debug` profile, checks the loopback debugging endpoint, and waits for the initial test-type page. The learner must complete any CAPTCHA. When the initial page is detected, the existing workflow starts automatically and processes at most one pending candidate, stopping at the payment page. The learner must personally authorise the declaration. The workflow stops if the website reports a security block. No proxy or security bypass is configured. The debug Chrome window remains open after the script stops and must be closed manually. Website mode is unverified against the live service and availability depends on DVSA access and rules.

The dashboard is a separate, local-only page for reviewing the next sheet row, copying candidate details, opening the normal GOV.UK booking page, and updating the row status after the operator completes the manual process. It does not launch browser automation, bypass checks, or submit payment information.

For Google Sheets, double-click `start-dashboard.command` on macOS (run `chmod +x start-dashboard.command` once if macOS asks), or run:

```bash
.venv/bin/python run.py --dashboard --input-source google --open-dashboard
```

For local Excel files, use:

```bash
.venv/bin/python run.py --dashboard --input-source local --open-dashboard
```

The dashboard opens at `http://127.0.0.1:8001/`. Select **Open GOV.UK booking service** to open the ordinary official page in a new browser tab. Keep the terminal window open while using the dashboard; press `Ctrl+C` when finished.
