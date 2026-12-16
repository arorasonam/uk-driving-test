import unittest
from unittest.mock import patch
from pathlib import Path

from testflow.automation import Workflow, WorkflowStop
from testflow.excel import load_candidates, load_centres
from testflow.models import InputError
from testflow.queue import QueueItem, run_queue

ROOT = Path(__file__).resolve().parents[1]


class CandidateCentersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = load_centres(ROOT / 'input/Driving_Test_Centres.xlsx')
        example = load_candidates(ROOT / 'input/Driving_Test_Candidates.xlsx', cls.registry, demo=True)[0]
        cls.row = example.model_dump()
        cls.row['licence_number'] = example.licence_number.get_secret_value()

    def candidate(self, names):
        return QueueItem(2, {**self.row, 'centers': names}).candidate(self.registry)

    def test_ordered_names_override_legacy_keys(self):
        candidate = self.candidate('Goodmayes, Hornchurch')
        self.assertEqual([self.registry[key].centre_name for key in candidate.centre_ids],
                         ['Goodmayes (London)', 'Hornchurch (London)'])

    def test_british_spelling_and_conflicting_columns(self):
        row = {**self.row, 'centres': 'Goodmayes, Hornchurch'}
        row.pop('centers', None)
        candidate = QueueItem(2, row).candidate(self.registry)
        self.assertEqual(len(candidate.centre_ids), 2)
        with self.assertRaises(InputError):
            QueueItem(2, {**row, 'centers': 'Brentwood'}).candidate(self.registry)

    def test_invalid_missing_and_duplicate_names_fail(self):
        for names in ('', 'Unknown centre', 'Goodmayes, Goodmayes', ', '.join(['Goodmayes'] * 21)):
            with self.subTest(names=names), self.assertRaises(InputError):
                self.candidate(names)

    def test_higher_priority_is_checked_first_even_if_shown_later(self):
        candidate = self.candidate('Goodmayes, Hornchurch')
        worker = object.__new__(Workflow)
        worker.candidate, worker.centres, worker.completed = candidate, self.registry, [4]
        goodmayes, hornchurch = (self.registry[key] for key in candidate.centre_ids)
        worker.emit = lambda *args: None
        worker.guard = lambda: None
        worker.calendar_matches = lambda centre: True
        worker.find_slots = lambda centre: [centre.centre_name]
        class Page:
            def goto(self, *args, **kwargs): pass
        worker.page = Page()
        def pages(skip_unavailable=False):
            worker.result_centres_seen.add(hornchurch.centre_id)
            yield 1, [(hornchurch, 'hornchurch')]
            worker.result_centres_seen.add(goodmayes.centre_id)
            yield 1, [(goodmayes, 'goodmayes')]
        worker.centre_result_pages = pages
        self.assertEqual(worker.find_appointment(), 'Goodmayes (London)')

    def test_no_match_is_not_retried(self):
        worker = object.__new__(Workflow)
        calls = []
        def search():
            calls.append(1)
            raise WorkflowStop('NO_MATCH', 'No dates')
        worker.find_appointment = search
        with self.assertRaises(WorkflowStop):
            worker.find_appointment_with_retries()
        self.assertEqual(len(calls), 1)

    def test_search_limit_is_never_retried(self):
        worker = object.__new__(Workflow)
        worker.candidate = self.candidate('Goodmayes')
        def blocked(): raise WorkflowStop('SEARCH_LIMIT', 'Limit reached')
        worker.find_appointment = blocked
        with self.assertRaises(WorkflowStop) as caught:
            worker.find_appointment_with_retries()
        self.assertEqual(caught.exception.status, 'SEARCH_LIMIT')

    def test_existing_booking_message_is_recognised(self):
        worker = object.__new__(Workflow)
        class Body:
            def inner_text(self): return 'Records show you already have a booking for this type of test.'
        class Page:
            def locator(self, selector): return Body()
        worker.page = Page()
        with self.assertRaises(WorkflowStop) as caught:
            worker.check_existing_booking()
        self.assertEqual(caught.exception.status, 'ALREADY_BOOKED')

    def test_declaration_timeout_does_not_change_captcha_timeout(self):
        worker = object.__new__(Workflow)
        worker.declaration_timeout = 60
        worker.manual_timeout = 600
        worker.emit = lambda *args: None
        with patch('testflow.automation.time.monotonic', side_effect=[0, 61]):
            with self.assertRaises(WorkflowStop) as caught:
                worker.wait_manual('LEARNER_DECLARATION', lambda: False)
        self.assertIn('within 60 seconds', str(caught.exception))
        with patch('testflow.automation.time.monotonic', side_effect=[0, 601]):
            with self.assertRaises(WorkflowStop) as caught:
                worker.wait_manual('CAPTCHA', lambda: False)
        self.assertIn('within 600 seconds', str(caught.exception))

    def test_queue_advances_after_candidate_outcome_and_stops_on_limit_or_success(self):
        for first_status in ('NO_MATCH', 'ALREADY_BOOKED'):
          for final_status in ('SEARCH_LIMIT', 'PAYMENT_HANDOVER', 'BLOCKED'):
            with self.subTest(first=first_status, status=final_status):
                rows = [{**self.row, 'centers': 'Goodmayes', 'licence_number': f'DEMO-LICENCE-{i}'} for i in range(3)]
                items = [QueueItem(i + 2, row) for i, row in enumerate(rows)]
                class Table:
                    def read(self): return [], [(i + 2, row) for i, row in enumerate(rows)]
                class Queue:
                    table = Table()
                    def pending(self): return items
                    def claim(self, item): pass
                    def update(self, *args, **kwargs): pass
                    def record_selection(self, *args): pass
                class Store:
                    def acquire(self, candidate): return candidate.candidate_id
                    def event(self, *args): pass
                    def release(self, *args): pass
                calls = []
                def runner(candidate, run_id):
                    calls.append(candidate)
                    return {'status': first_status if len(calls) == 1 else final_status}
                results = run_queue(Queue(), self.registry, runner, Store(), continue_only_no_match=True)
                self.assertEqual(len(calls), 2)
                self.assertEqual([result['status'] for result in results], [first_status, final_status])


if __name__ == '__main__':
    unittest.main()
