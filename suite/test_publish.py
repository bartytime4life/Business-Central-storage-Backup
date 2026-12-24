import json
import unittest
from unittest.mock import patch

import publish

APP, CENTRAL = 'Sales', publish.APPS[0]


def run(id, conclusion='success', workflow=1, status='completed', path='.github/workflows/checks.yml'):
    return dict(id=id, workflow_id=workflow, name='Checks', path=path, status=status,
                conclusion=conclusion, html_url='https://github.com/run')


class Untested(unittest.TestCase):
    def reason(self, *runs, app=APP):
        with patch.object(publish, 'output', return_value=json.dumps({'workflow_runs': runs})) as call:
            result = publish.untested(app, 'a' * 40)
        self.assertIn('head_sha=' + 'a' * 40 + '&branch=main&event=push', call.call_args.args[2])
        return result

    def test_passed(self):
        self.assertIsNone(self.reason(run(1), run(2, 'skipped', 2)))

    def test_not_passed(self):
        self.assertIn('not started', self.reason())
        self.assertIn('still running', self.reason(run(1), run(2, None, 2, 'queued')))
        for conclusion in ('failure', 'cancelled', 'timed_out', 'action_required'):
            self.assertIn(conclusion, self.reason(run(1), run(2, conclusion, 2)))

    def test_newest_run_counts(self):
        self.assertIsNone(self.reason(run(2), run(1, 'failure')))
        self.assertIn('failure', self.reason(run(1), run(2, 'failure')))

    def test_central_does_not_wait_for_this_workflow(self):
        release = run(1, None, 9, 'in_progress', '.github/workflows/windows-suite.yml')
        self.assertIsNone(self.reason(release, run(2), app=CENTRAL))
        self.assertIn('not started', self.reason(release, app=CENTRAL))


class Release(unittest.TestCase):
    def test_nothing_is_built_or_published_while_one_app_fails(self):
        commits = {app: 'a' * 40 for app in publish.APPS}
        env = {'GITHUB_REPOSITORY': publish.CENTRAL, 'GITHUB_REF': 'refs/heads/main', 'GITHUB_STEP_SUMMARY': ''}
        with patch.dict(publish.os.environ, env), patch.object(publish, 'revisions', return_value=commits), \
                patch.object(publish, 'output', side_effect=['a' * 40, '[]']), \
                patch.object(publish, 'untested', side_effect=lambda app, sha: 'failed' if app == APP else None), \
                patch.object(publish.subprocess, 'run') as started, patch('builtins.print') as shown:
            publish.main()
        started.assert_not_called()
        self.assertIn('Sales: failed', shown.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
