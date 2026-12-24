import json
import unittest
from unittest.mock import patch

import publish as p


def run(number, conclusion='success', path='test', status='completed'):
    return {'id': number, 'path': f'.github/workflows/{path}.yml', 'status': status, 'conclusion': conclusion}


class Checks(unittest.TestCase):
    def passed(self, *runs, files=('.github/workflows/test.yml',)):
        def output(*args):
            if '/git/trees/' in args[-1]:
                return json.dumps({'tree': [{'path': name} for name in files]})
            return json.dumps({'workflow_runs': runs})
        with patch.object(p, 'output', output):
            return p.passed('Sales', 'abc')

    def test_every_workflow_must_pass(self):
        self.assertTrue(self.passed(run(1), run(2, 'skipped', 'windows')))
        for conclusion in ('failure', 'cancelled', 'timed_out'):
            self.assertFalse(self.passed(run(1), run(2, conclusion, 'windows')))
        self.assertFalse(self.passed(run(1), run(2, None, 'windows', 'in_progress')))

    def test_a_newer_run_replaces_an_older_one(self):
        self.assertTrue(self.passed(run(2), run(1, 'failure')))
        self.assertFalse(self.passed(run(2, 'failure'), run(1)))

    def test_the_wiki_does_not_count(self):
        self.assertTrue(self.passed(run(1), run(2, 'failure', 'wiki')))
        self.assertFalse(self.passed(run(2, 'success', 'wiki')))

    def test_no_runs(self):
        self.assertFalse(self.passed())
        self.assertTrue(self.passed(files=('server.mjs',)))

    def test_only_the_app_that_failed_waits(self):
        old = {app: 'old' for app in p.APPS}
        new = {app: 'new' for app in p.APPS}
        commits, waiting = p.choose(new, old, lambda repo, commit: repo != 'Accounting')
        self.assertEqual(waiting, ['Accounting'])
        self.assertEqual(commits, {**new, 'Accounting': 'old'})
        # A version that is already released is not checked again.
        self.assertEqual(p.choose(old, old, lambda *_: False), (old, []))
        commits, _ = p.choose(new, {}, lambda repo, commit: repo != 'Sales')
        self.assertIsNone(commits['Sales'])

    def test_released_versions(self):
        self.assertEqual(p.released(None), {})
        self.assertEqual(p.released({'assets': []}), {})
        with patch.object(p, 'output', return_value='{"Sales": "abc"}'):
            self.assertEqual(p.released({'tag_name': 'suite-1', 'assets': [{'name': 'versions.json'}]}), {'Sales': 'abc'})


if __name__ == '__main__':
    unittest.main()
