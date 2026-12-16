import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from testflow.timing import NavigationTimer


class NavigationTimerTests(unittest.TestCase):
    def test_main_frame_response_is_timed_without_recording_url(self):
        page = SimpleNamespace(main_frame=object(), on=Mock(), remove_listener=Mock())
        emit = Mock()
        ticks = iter([10.0, 10.75])
        timer = NavigationTimer(page, emit, clock=lambda: next(ticks))
        request = Mock()
        request.is_navigation_request.return_value = True
        request.frame = page.main_frame
        request.url = 'https://example.invalid/private-session'
        timer.attach()
        timer.on_request(request)
        timer.on_response(SimpleNamespace(request=request, status=200))
        self.assertIn('750 ms', emit.call_args.args[1])
        self.assertNotIn('private-session', emit.call_args.args[1])
        timer.close()
        self.assertEqual(page.remove_listener.call_count, 3)

    def test_subresource_is_ignored(self):
        page = SimpleNamespace(main_frame=object(), on=Mock(), remove_listener=Mock())
        emit = Mock()
        timer = NavigationTimer(page, emit)
        request = Mock()
        request.is_navigation_request.return_value = False
        timer.on_request(request)
        timer.on_response(SimpleNamespace(request=request, status=200))
        emit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
