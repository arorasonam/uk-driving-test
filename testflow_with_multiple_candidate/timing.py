"""Redacted, passive timing for main-frame navigation responses."""
import time
from playwright.sync_api import Error as PlaywrightError


class NavigationTimer:
    def __init__(self, page, emit, clock=time.monotonic):
        self.page, self.emit, self.clock = page, emit, clock
        self.started = {}

    def attach(self):
        self.page.on('request', self.on_request)
        self.page.on('response', self.on_response)
        self.page.on('requestfailed', self.on_failed)

    def close(self):
        for event, callback in [('request', self.on_request), ('response', self.on_response),
                                ('requestfailed', self.on_failed)]:
            self.page.remove_listener(event, callback)
        self.started.clear()

    def on_request(self, request):
        try:
            if request.is_navigation_request() and request.frame == self.page.main_frame:
                self.started[request] = self.clock()
        except PlaywrightError:
            pass

    def on_response(self, response):
        request = response.request
        started = self.started.pop(request, None)
        if started is not None:
            elapsed = max(0, round((self.clock() - started) * 1000))
            self.emit('TIMING', f'Main-page request to response headers: {elapsed} ms (HTTP {response.status}; includes network and server time).')

    def on_failed(self, request):
        started = self.started.pop(request, None)
        if started is not None:
            elapsed = max(0, round((self.clock() - started) * 1000))
            self.emit('TIMING', f'Main-page request failed after {elapsed} ms.')
