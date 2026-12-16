"""Launcher for local demonstration and the existing website workflow."""
import os
import json
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent


def ready_dvsa_tab(targets):
    """Only recognise one initial booking tab, never a security/error page."""
    if not isinstance(targets, list):
        return False
    pages = []
    for target in targets:
        if not isinstance(target, dict) or target.get('type') != 'page':
            continue
        try:
            parsed = urlsplit(target.get('url', ''))
            if parsed.scheme == 'https' and parsed.hostname == 'driverpracticaltest.dvsa.gov.uk':
                pages.append((target, parsed))
        except ValueError:
            continue
    return (len(pages) == 1 and pages[0][1].path == '/application'
            and str(pages[0][0].get('title', '')).strip().casefold() == 'type of test')


class DemoLauncher:
    def __init__(self, window, initial_mode='website'):
        self.window = window
        self.process = None
        self.demo_data = None
        self.website_preparing = False
        self.wait_event = None
        self.messages = queue.Queue()
        window.title('Driving Test Launcher')
        window.geometry('720x500')
        window.protocol('WM_DELETE_WINDOW', self.close)
        frame = ttk.Frame(window, padding=20)
        frame.pack(fill='both', expand=True)
        ttk.Label(frame, text='Driving test launcher', font=('Arial', 18, 'bold')).pack(anchor='w')
        self.mode = tk.StringVar(value=initial_mode)
        choices = ttk.Frame(frame)
        choices.pack(anchor='w', pady=(8, 4))
        self.mode_options = []
        for label, mode in [
            # ('Local demo', 'local'),
            # ('Local demo: Show more recovery', 'local-reconnect'),
            ('Website (Google Sheets)', 'website'),
        ]:
            option = ttk.Radiobutton(choices, text=label, variable=self.mode, value=mode, command=self.update_wifi_entry)
            option.pack(side='left', padx=(0, 12))
            self.mode_options.append(option)
        ttk.Label(frame, text='Website mode uses real candidate data and stops for security checks.').pack(anchor='w', pady=(4, 14))
        self.wifi_frame = ttk.Frame(frame)
        self.wifi_label_var = tk.StringVar(value='Saved Wi-Fi network (optional, macOS)')
        ttk.Label(self.wifi_frame, textvariable=self.wifi_label_var).pack(side='left')
        self.wifi_network = tk.StringVar()
        self.wifi_entry = ttk.Entry(self.wifi_frame, textvariable=self.wifi_network, width=28)
        self.wifi_entry.pack(side='left', padx=(8, 0))
        self.wifi_hint_var = tk.StringVar(value='Switches on centre list 2')
        ttk.Label(self.wifi_frame, textvariable=self.wifi_hint_var).pack(side='left', padx=(8, 0))

        self.auto_wifi_frame = ttk.Frame(frame)
        self.auto_wifi_switch = tk.BooleanVar(value=True)
        self.auto_wifi_check = ttk.Checkbutton(
            self.auto_wifi_frame,
            text='Auto-switch sheet Wi-Fi every',
            variable=self.auto_wifi_switch,
            command=self.update_wifi_entry,
        )
        self.auto_wifi_check.pack(side='left')
        self.wifi_interval = tk.StringVar(value='15')
        self.wifi_interval_spin = ttk.Spinbox(
            self.auto_wifi_frame,
            from_=5,
            to=120,
            increment=5,
            textvariable=self.wifi_interval,
            width=4,
        )
        self.wifi_interval_spin.pack(side='left', padx=(6, 6))
        ttk.Label(self.auto_wifi_frame, text='seconds when no dates are available (macOS)').pack(side='left')

        self.controls = ttk.Frame(frame)
        self.controls.pack(fill='x')
        self.update_wifi_entry()
        controls = self.controls
        self.start_button = ttk.Button(controls, text='Start', command=self.start)
        self.start_button.pack(side='left')
        self.continue_button = ttk.Button(controls, text='Continue after checks', command=self.continue_website, state='disabled')
        self.continue_button.pack(side='left', padx=8)
        self.stop_button = ttk.Button(controls, text='Stop', command=self.stop, state='disabled')
        self.stop_button.pack(side='left', padx=8)
        self.status = tk.StringVar(value='Ready')
        ttk.Label(frame, textvariable=self.status).pack(anchor='w', pady=(14, 6))
        self.output = scrolledtext.ScrolledText(frame, height=18, wrap='word', state='disabled')
        self.output.pack(fill='both', expand=True)
        window.after(100, self.poll)

    def write(self, text):
        self.output.configure(state='normal')
        self.output.insert('end', text)
        self.output.see('end')
        self.output.configure(state='disabled')

    def set_mode_options(self, state):
        for option in self.mode_options:
            option.configure(state=state)
        self.update_wifi_entry(state)

    def update_wifi_entry(self, state='normal'):
        mode = self.mode.get()
        if mode == 'local-reconnect':
            self.auto_wifi_frame.pack_forget()
            if not self.wifi_frame.winfo_manager():
                self.wifi_frame.pack(fill='x', pady=(0, 12), before=self.controls)
            self.wifi_entry.configure(state='normal' if (state == 'normal' and sys.platform == 'darwin') else 'disabled')
        elif mode == 'website':
            self.wifi_frame.pack_forget()
            if not self.auto_wifi_frame.winfo_manager():
                self.auto_wifi_frame.pack(fill='x', pady=(0, 12), before=self.controls)
            check_enabled = state == 'normal' and sys.platform == 'darwin'
            self.auto_wifi_check.configure(state='normal' if check_enabled else 'disabled')
            interval_enabled = check_enabled and self.auto_wifi_switch.get()
            self.wifi_interval_spin.configure(state='normal' if interval_enabled else 'disabled')
        else:
            self.wifi_frame.pack_forget()
            self.auto_wifi_frame.pack_forget()

    def website_command(self):
        command = [sys.executable, '-u', str(ROOT / 'run.py'), '--mode', 'website', '--input-source', 'google',
                   '--connect-url', 'http://127.0.0.1:9222', '--accept-learner-declaration',
                   '--manual-timeout', '600', '--stop-at', 'payment', '--retry-search']
        if self.auto_wifi_switch.get():
            try:
                interval = float(self.wifi_interval.get().strip())
                if interval < 5:
                    interval = 5.0
            except ValueError:
                interval = 15.0
            command += ['--wifi-switch-interval', f'{interval:g}']
        else:
            command.append('--no-wifi-switch')
        return command

    def start(self):
        if self.website_preparing or (self.process and self.process.poll() is None):
            return
        if self.mode.get() in ('local', 'local-reconnect'):
            # Isolate fictional demo locks from real candidate runs.
            self.demo_data = tempfile.TemporaryDirectory(prefix='driving-test-demo-')
            demo = '--demo-show-more' if self.mode.get() == 'local-reconnect' else '--demo'
            command = [sys.executable, '-u', str(ROOT / 'run.py'), '--mode', 'local', demo, '--channel', 'chrome', '--stop-at', 'payment', '--data-dir', self.demo_data.name]
            if demo == '--demo-show-more':
                command.append('--pause-for-wifi')
                network = self.wifi_network.get()
                if network.strip() and sys.platform == 'darwin':
                    command.append(f'--demo-wifi-network={network}')
        else:
            if sys.platform != 'darwin':
                messagebox.showerror('Mac required', 'This debug Chrome setup is available on macOS only.')
                return
            if not messagebox.askyesno('Start website mode', 'Are you the learner in the first Pending row, and do you authorise accepting the learner declaration for your own booking? Complete all security checks yourself.'):
                return
            self.website_preparing = True
            self.wait_event = threading.Event()
            self.start_button.configure(state='disabled')
            self.set_mode_options('disabled')
            self.stop_button.configure(state='normal')
            self.status.set('Opening debug Chrome…')
            self.write('\nOpening Chrome with the existing debug profile.\n')
            threading.Thread(target=self.open_debug_chrome, args=(self.wait_event,), daemon=True).start()
            return
        self.launch_process(command)

    def open_debug_chrome(self, cancel):
        try:
            profile = str(Path.home() / 'dvsa-chrome-debug')
            result = subprocess.run(['/usr/bin/open', '-na', 'Google Chrome', '--args',
                                     '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=9222',
                                     f'--user-data-dir={profile}', 'https://driverpracticaltest.dvsa.gov.uk/application'],
                                    capture_output=True, text=True, timeout=15)
            if result.returncode:
                raise RuntimeError('Could not open Chrome. Check that Google Chrome is installed.')
            opener = build_opener(ProxyHandler({}))
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not cancel.is_set():
                try:
                    with opener.open('http://127.0.0.1:9222/json/version', timeout=2) as response:
                        if response.status == 200:
                            break
                    cancel.wait(0.5)
                except (URLError, OSError, TimeoutError):
                    cancel.wait(0.5)
            else:
                if cancel.is_set():
                    return
                raise RuntimeError('Chrome did not expose the debugging endpoint on port 9222 within 30 seconds.')
            self.messages.put(('debug_waiting', (cancel, 'Complete any security checks in Chrome. The launcher will continue once the initial test-type page is ready.\n')))
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline and not cancel.is_set():
                try:
                    with opener.open('http://127.0.0.1:9222/json/list', timeout=2) as response:
                        targets = json.loads(response.read(1024 * 1024).decode('utf-8'))
                    if ready_dvsa_tab(targets):
                        self.messages.put(('debug_ready', (cancel, 'Initial page detected; starting the existing workflow.\n')))
                        return
                except (URLError, OSError, TimeoutError, ValueError, UnicodeError):
                    pass
                cancel.wait(1)
            if not cancel.is_set():
                raise RuntimeError('Initial test-type page was not detected within 10 minutes. No workflow started.')
        except (OSError, subprocess.SubprocessError, RuntimeError) as error:
            self.messages.put(('debug_error', (cancel, str(error))))

    def continue_website(self):
        if not self.website_preparing:
            return
        self.wait_event.set()
        self.website_preparing = False
        self.continue_button.configure(state='disabled')
        self.launch_process(self.website_command())

    def launch_process(self, command):
        try:
            self.process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, text=True, bufsize=1)
        except OSError as error:
            if self.demo_data:
                self.demo_data.cleanup()
                self.demo_data = None
            messagebox.showerror('Unable to start', str(error))
            self.start_button.configure(state='normal')
            self.set_mode_options('normal')
            self.stop_button.configure(state='disabled')
            return
        self.start_button.configure(state='disabled')
        self.stop_button.configure(state='normal')
        self.set_mode_options('disabled')
        self.status.set('Starting…')
        self.write('\nStarting run. Chrome may take a few seconds to open.\n')
        threading.Thread(target=self.read_output, args=(self.process,), daemon=True).start()

    def read_output(self, process):
        for line in process.stdout:
            self.messages.put(('line', line))
        self.messages.put(('finished', process.wait()))

    def poll(self):
        try:
            while True:
                kind, value = self.messages.get_nowait()
                if kind == 'line':
                    self.write(value)
                    if '] WAITING_FOR_WIFI_SWITCH:' in value:
                        self.status.set('Paused for Wi-Fi switch. Confirm in Chrome.')
                    elif '] MORE_CENTRES_RETRY:' in value:
                        self.status.set('Retrying Show more results…')
                    elif '] FIND_CENTRE_RETRY:' in value:
                        self.status.set('Retrying with Find test centres…')
                    elif '] SWITCHING_WIFI:' in value:
                        self.status.set('Switching Wi-Fi…')
                    elif '] WIFI_SWITCH_CONFIRMED:' in value:
                        self.status.set('Wi-Fi connected. Refreshing centre list 2…'
                                        if self.mode.get() == 'local-reconnect'
                                        else 'Wi-Fi switched. Continuing search…')
                    elif '] WIFI_SWITCH_UNCONFIRMED:' in value:
                        self.status.set('Check Wi-Fi in macOS and continue in Chrome.'
                                        if self.mode.get() == 'local-reconnect'
                                        else 'Wi-Fi switch unconfirmed — continuing search')
                    elif '] WAITING_FOR_CONNECTION:' in value:
                        self.status.set('Refreshing the centre results…')
                    elif '] RESUMING:' in value and self.mode.get() == 'local-reconnect':
                        self.status.set('Checking the remaining centres…')
                    elif 'PAYMENT_HANDOVER' in value:
                        self.status.set('Local payment preview reached' if self.mode.get() != 'website'
                                        else 'Payment page reached — complete payment manually')
                    elif 'PAGE_ERROR' in value or 'Could not ' in value:
                        self.status.set('Stopped with an error — see output below')
                elif kind == 'debug_waiting':
                    if self.website_preparing and value[0] is self.wait_event:
                        self.write(value[1])
                        self.write('If the test-type page is visible but automatic detection does not start, click Continue after checks.\n')
                        self.status.set('Complete security checks in Chrome')
                        self.continue_button.configure(state='normal')
                elif kind == 'debug_ready':
                    if self.website_preparing and value[0] is self.wait_event:
                        self.write(value[1])
                        self.continue_website()
                elif kind == 'debug_error':
                    if self.website_preparing and value[0] is self.wait_event:
                        self.website_preparing = False
                        self.write(value[1] + '\n')
                        self.status.set('Could not prepare Chrome')
                        self.start_button.configure(state='normal')
                        self.continue_button.configure(state='disabled')
                        self.stop_button.configure(state='disabled')
                        self.set_mode_options('normal')
                elif kind == 'finished':
                    if self.demo_data:
                        self.demo_data.cleanup()
                        self.demo_data = None
                    self.start_button.configure(state='normal')
                    self.continue_button.configure(state='disabled')
                    self.stop_button.configure(state='disabled')
                    self.set_mode_options('normal')
                    self.status.set('Finished — close the debug Chrome window yourself if it is open' if value == 0 else f'Stopped (exit code {value})')
        except queue.Empty:
            pass
        self.window.after(100, self.poll)

    def stop(self):
        if self.website_preparing:
            self.wait_event.set()
            self.website_preparing = False
            self.continue_button.configure(state='disabled')
            self.start_button.configure(state='normal')
            self.stop_button.configure(state='disabled')
            self.set_mode_options('normal')
            self.status.set('Stopped — close the debug Chrome window yourself')
            return
        process = self.process
        if not process or process.poll() is not None:
            return
        self.status.set('Stopping…')
        self.continue_button.configure(state='disabled')
        try:
            # EOF releases the existing handover prompt; SIGINT also stops a run
            # that has not yet reached it, allowing the script to clean up.
            if process.stdin:
                process.stdin.close()
            if os.name == 'nt':
                process.terminate()
            else:
                process.send_signal(signal.SIGINT)
        except (OSError, ValueError):
            pass

    def close(self):
        self.stop()
        self.window.destroy()


if __name__ == '__main__':
    root = tk.Tk()
    # DemoLauncher(root, initial_mode='local-reconnect' if '--show-more-demo' in sys.argv[1:] else 'website')
    DemoLauncher(root, initial_mode='website')
    root.mainloop()
