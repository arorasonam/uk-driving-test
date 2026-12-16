import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from testflow.excel import load_candidates, load_centres
from testflow.models import InputError
from testflow.queue import run_queue
from testflow.telegram import TelegramNotifier, load_notifier

ROOT = Path(__file__).resolve().parents[1]
TOKEN = '123456:' + 'a' * 30


class FakeSession:
    def __init__(self, failed=None):
        self.failed = failed or set()
        self.calls = []

    def post(self, url, **kwargs):
        chat_id = kwargs['json']['chat_id']
        self.calls.append(chat_id)
        response = type('Response', (), {})()
        if chat_id in self.failed:
            response.status_code = 403
            response.json = lambda: {'ok': False, 'error_code': 403}
        else:
            response.status_code = 200
            response.json = lambda: {'ok': True, 'result': {'message_id': int(chat_id) + 1, 'chat': {'id': int(chat_id)}}}
        return response


class MultipleRecipientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        centres = load_centres(ROOT / 'input/Driving_Test_Centres.xlsx')
        cls.candidate = load_candidates(ROOT / 'input/Driving_Test_Candidates.xlsx', centres, demo=True)[0]

    def result(self):
        return {'demo': True, 'status': 'PAYMENT_HANDOVER',
                'selection': {'centre_name': 'Brentwood', 'starts_at_uk': '2027-04-27T09:20:00+01:00'}}

    def test_all_recipients_are_notified_once(self):
        session = FakeSession()
        result = self.result()
        self.assertTrue(TelegramNotifier(TOKEN, ['101', '202'], session)(self.candidate, result))
        self.assertEqual(session.calls, ['101', '202'])
        self.assertEqual([item['status'] for item in result['telegram_deliveries']], ['accepted', 'accepted'])
        self.assertEqual([item['message_id'] for item in result['telegram_deliveries']], [102, 203])

    def test_partial_failure_records_both_results_without_retry(self):
        session = FakeSession({'202'})
        result = self.result()
        with self.assertRaises(InputError):
            TelegramNotifier(TOKEN, ['101', '202', '303'], session)(self.candidate, result)
        self.assertEqual(session.calls, ['101', '202', '303'])
        self.assertEqual([item['status'] for item in result['telegram_deliveries']],
                         ['accepted', 'failed_or_uncertain', 'accepted'])
        self.assertNotIn(TOKEN, str(result))

    def test_legacy_and_multiple_configuration(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'telegram.json'
            for settings, expected in [({'chat_id': '101'}, ['101']), ({'chat_ids': ['101', '202']}, ['101', '202'])]:
                path.write_text(json.dumps({'enabled': True, 'bot_token': TOKEN, **settings}))
                self.assertEqual(load_notifier(path)._chat_ids, expected)
            for settings in [{'chat_ids': ['101', '101']}, {'chat_id': '101', 'chat_ids': ['202']}, {'chat_ids': '101,202'}]:
                path.write_text(json.dumps({'enabled': True, 'bot_token': TOKEN, **settings}))
                with self.assertRaises(InputError):
                    load_notifier(path)

    def test_queue_completion_requires_all_recipients(self):
        candidate = self.candidate
        class Item:
            number = 2
            raw = {'licence_number': 'DEMO-LICENCE-01'}
            def candidate(self, centres):
                return candidate
        class Queue:
            def __init__(self):
                self.status = 'Pending'
                self.table = self
            def pending(self): return [Item()]
            def read(self): return [], [(2, Item.raw)]
            def claim(self, item): self.status = 'In Progress'
            def record_selection(self, item, selection): pass
            def update(self, item, status, error=''): self.status = status
        class Store:
            def acquire(self, candidate): return 'mock-run'
            def event(self, *args): pass
            def release(self, run_id): pass
        for failed, expected in [(set(), 'Completed'), ({'202'}, 'Failed')]:
            queue = Queue()
            notify = TelegramNotifier(TOKEN, ['101', '202'], FakeSession(failed))
            result = run_queue(queue, {}, lambda candidate, run_id: self.result(), Store(), notify=notify)[0]
            self.assertEqual(queue.status, expected)
            self.assertEqual(result['notification_sent'], not bool(failed))
            self.assertEqual(len(result['telegram_deliveries']), 2)


if __name__ == '__main__':
    unittest.main()
