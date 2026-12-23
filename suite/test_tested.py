import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import publish
import tested
import updater

PASS, FAIL = ('completed', 'success'), ('completed', 'failure')
WAITING = ('queued', None)


def run(outcome, path='checks.yml', event='push', number=1):
    return dict(status=outcome[0], conclusion=outcome[1], event=event, run_number=number,
                path='.github/workflows/' + path)


class Results(unittest.TestCase):
    def check(self, *runs):
        with patch.object(tested, 'output', return_value=json.dumps({'workflow_runs': runs})):
            return tested.result('Sales', 'a' * 40)

    def test_every_test_workflow_must_pass(self):
        self.assertEqual(self.check(run(PASS)), 'passed')
        self.assertEqual(self.check(run(PASS), run(PASS, 'windows.yml')), 'passed')
        self.assertEqual(self.check(run(PASS), run(FAIL, 'windows.yml')), 'tests did not pass')
        self.assertEqual(self.check(run(PASS), run(WAITING, 'windows.yml')), 'tests have not finished')
        self.assertEqual(self.check(run(WAITING), run(FAIL, 'windows.yml')), 'tests did not pass')
        for conclusion in ('cancelled', 'timed_out', 'skipped'):
            self.assertEqual(self.check(run(('completed', conclusion))), 'tests did not pass')

    def test_wiki_and_pull_requests_do_not_count(self):
        self.assertEqual(self.check(), 'no tests ran on GitHub')
        self.assertEqual(self.check(run(PASS, 'wiki.yml')), 'no tests ran on GitHub')
        self.assertEqual(self.check(run(PASS, event='pull_request')), 'no tests ran on GitHub')
        self.assertEqual(self.check(run(PASS), run(FAIL, 'wiki.yml')), 'passed')

    def test_newest_run_of_a_workflow_decides(self):
        rerun = run(PASS, event='workflow_dispatch', number=2)
        self.assertEqual(self.check(rerun, run(FAIL)), 'passed')
        self.assertEqual(self.check(run(PASS), run(FAIL, number=2)), 'tests did not pass')


class Repository(unittest.TestCase):
    """Real Git history standing in for an app's GitHub repository."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / 'origin'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'uploadpack.allowFilter', 'true')
        self.first = self.commit('first')

    def git(self, *args, folder=None):
        return subprocess.check_output(
            ['git', '-C', str(folder or self.repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
             '-c', 'core.autocrlf=false', *args], text=True, stderr=subprocess.DEVNULL).strip()

    def commit(self, text):
        (self.repo / 'server.mjs').write_text(text)
        self.git('add', '.')
        self.git('commit', '-qm', text)
        return self.git('rev-parse', 'HEAD')

    def local(self, args, name='Sales'):
        url = f'https://github.com/{tested.OWNER}/{name}.git'
        return [self.repo.as_uri() if arg == url else arg for arg in args]


class Choices(Repository):
    def choose(self, tip, published, results):
        real = tested.output
        with patch.object(tested, 'output', lambda *args: real(*self.local(args))), \
                patch.object(tested, 'result', lambda repo, sha: results.get(sha, 'tests did not pass')):
            return tested.choose('Sales', 'Sales', tip, published)

    def test_newest_passing_version_is_used(self):
        second, third, fourth = (self.commit(text) for text in ('second', 'third', 'fourth'))
        passed = {self.first: 'passed', second: 'passed', fourth: 'passed'}
        self.assertEqual(self.choose(fourth, self.first, passed), (fourth, None))
        passed[fourth] = 'tests have not finished'
        sha, note = self.choose(fourth, self.first, passed)
        self.assertEqual(sha, second)
        self.assertIn('tests have not finished', note)
        self.assertIn(second[:10], note)

    def test_released_version_never_goes_backwards(self):
        second, third = self.commit('second'), self.commit('third')
        sha, note = self.choose(third, second, {self.first: 'passed'})
        self.assertEqual(sha, second)
        self.assertIn('Keeping the released version', note)
        sha, note = self.choose(third, third, {self.first: 'passed', second: 'passed'})
        self.assertEqual(sha, third)
        self.assertIn('already released', note)

    def test_only_commits_made_on_main_are_used(self):
        self.git('checkout', '-qb', 'feature')
        branch = self.commit('branch')
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', '-m', 'merge', 'feature')
        tip = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.choose(tip, self.first, {branch: 'passed'})[0], self.first)

    def test_app_never_released_needs_a_pass(self):
        with self.assertRaisesRegex(SystemExit, 'Sales has no version'):
            self.choose(self.first, None, {})
        second = self.commit('second')
        self.assertEqual(self.choose(second, None, {self.first: 'passed'})[0], self.first)


class Selection(unittest.TestCase):
    def test_one_held_app_does_not_stop_the_others(self):
        tips = {app: 'b' * 40 for app in publish.APPS}
        published = {app: 'a' * 40 for app in publish.APPS}

        def choose(app, repo, tip, old):
            return (old, 'Sales is on hold') if app == 'Sales' else (tip, None)
        printed = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            summary = Path(folder) / 'summary.md'
            with patch.object(publish, 'choose', choose), contextlib.redirect_stdout(printed), \
                    patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(summary)):
                commits, notes = publish.select(tips, published)
            self.assertIn('Sales is on hold', summary.read_text())
        self.assertEqual(commits, dict(tips, Sales='a' * 40))
        self.assertEqual(notes, ['Sales is on hold'])
        self.assertIn('::warning', printed.getvalue())


class Checkouts(Repository):
    """A Git checkout must accept a release that is older than main."""
    def setUp(self):
        super().setUp()
        self.second, self.third = self.commit('second'), self.commit('third')
        self.checkout = self.base / 'Sales'
        self.git('clone', '-q', str(self.repo), str(self.checkout))
        self.git('remote', 'set-url', 'origin', f'https://github.com/{tested.OWNER}/Sales.git', folder=self.checkout)

    def plan(self, installed, release):
        self.git('reset', '-q', '--hard', installed, folder=self.checkout)
        real = updater.run
        with patch.object(updater, 'run', lambda args, root: real(self.local(args), root)):
            advance = updater.git_plan('Sales', self.checkout, release)
            if advance:
                advance()
        return self.git('rev-parse', 'HEAD', folder=self.checkout)

    def test_moves_to_the_release_and_no_further(self):
        self.assertEqual(self.plan(self.first, self.second), self.second)

    def test_newer_checkout_is_left_alone(self):
        self.assertEqual(self.plan(self.third, self.second), self.third)

    def test_release_outside_main_is_refused(self):
        self.git('checkout', '-qb', 'other', self.first)
        other = self.commit('other')
        self.git('fetch', '-q', str(self.repo), 'other', folder=self.checkout)
        with self.assertRaisesRegex(ValueError, 'not on main'):
            self.plan(self.first, other)


if __name__ == '__main__':
    unittest.main()
