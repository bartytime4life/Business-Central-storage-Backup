import json
import unittest
from unittest.mock import patch

import publish as p

OLD, NEW = 'a' * 40, 'b' * 40


def run(id, file='ci.yml', status='completed', conclusion='success'):
    return dict(id=id, path='.github/workflows/' + file, name=file, status=status, conclusion=conclusion)


class Publish(unittest.TestCase):
    def checks(self, *runs):
        with patch.object(p, 'output', return_value=json.dumps({'workflow_runs': runs})):
            return p.checks('Sales', NEW)

    def test_checks(self):
        self.assertIsNone(self.checks(run(1)))
        self.assertIn('no checks', self.checks())
        self.assertIn('still', self.checks(run(1), run(2, 'windows.yml', 'in_progress', None)))
        self.assertEqual(self.checks(run(1), run(2, 'windows.yml', conclusion='failure')), 'failed windows.yml')
        self.assertIn('failed', self.checks(run(1, conclusion='cancelled')))
        # A later run of the same workflow replaces an earlier one, in either order.
        self.assertIsNone(self.checks(run(2), run(1, conclusion='failure')))
        self.assertIsNone(self.checks(run(1, conclusion='failure'), run(2)))
        self.assertIsNone(self.checks(run(1), run(2, 'wiki.yml', conclusion='failure')))
        self.assertIn('no checks', self.checks(run(1, 'wiki.yml')))

    def test_an_untested_app_stays_at_the_released_version(self):
        heads = dict.fromkeys(p.APPS, NEW)
        released = dict.fromkeys(p.APPS, OLD)
        with patch.object(p, 'checks', side_effect=lambda repo, sha: 'failed Tests' if repo == 'Sales' else None):
            commits, held = p.tested(heads, released)
        self.assertEqual(commits, dict(heads, Sales=OLD))
        self.assertEqual(held, [f'Sales stays at {OLD[:10]}, because {NEW[:10]} failed Tests.'])

    def test_released_commits_are_not_checked_again(self):
        with patch.object(p, 'checks', side_effect=AssertionError):
            self.assertEqual(p.tested(dict.fromkeys(p.APPS, OLD), dict.fromkeys(p.APPS, OLD))[1], [])

    def test_the_first_release_needs_every_app_to_pass(self):
        with patch.object(p, 'checks', return_value='is still being checked'), self.assertRaises(SystemExit):
            p.tested(dict.fromkeys(p.APPS, NEW), {})


if __name__ == '__main__':
    unittest.main()
