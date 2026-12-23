"""Choose the newest version of each app whose own GitHub tests passed."""
import json
import subprocess
import tempfile

OWNER = 'bartytime4life'
# Every other workflow that runs on main counts as a test.
NOT_TESTS = {'.github/workflows/wiki.yml'}
LIMIT = 50


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def result(repo, sha):
    """Return 'passed' or the reason this commit cannot be released."""
    query = f'repos/{OWNER}/{repo}/actions/runs?head_sha={sha}&branch=main&per_page=100'
    newest = {}
    for run in json.loads(output('gh', 'api', query))['workflow_runs']:
        if run['event'] in ('push', 'workflow_dispatch') and run['path'] not in NOT_TESTS:
            previous = newest.get(run['path'])
            if previous is None or run['run_number'] > previous['run_number']:
                newest[run['path']] = run
    if not newest:
        return 'no tests ran on GitHub'
    finished = [run for run in newest.values() if run['status'] == 'completed']
    if any(run['conclusion'] != 'success' for run in finished):
        return 'tests did not pass'
    return 'passed' if len(finished) == len(newest) else 'tests have not finished'


def older(repo, tip, published):
    """List main's own commits before tip, newest first, that are newer than the published one."""
    with tempfile.TemporaryDirectory() as folder:
        def git(*args):
            return output('git', '-C', folder, *args)
        # Commits only. No files from the app are downloaded or run.
        output('git', 'clone', '--quiet', '--bare', '--filter=tree:0', '--single-branch', '--branch', 'main',
               f'https://github.com/{OWNER}/{repo}.git', folder)
        commits = git('rev-list', '--first-parent', f'--max-count={LIMIT}', tip,
                      *(['^' + published] if published else [])).splitlines()[1:]
        if published and git('merge-base', published, tip) == published:
            # Skip commits that were on main before the published work was merged into it.
            commits = [sha for sha in commits if git('merge-base', published, sha) == published]
    return commits


def choose(app, repo, tip, published):
    """Return the commit to release and, if it is not the newest one, a note that says why."""
    reason = result(repo, tip)
    if reason == 'passed':
        return tip, None
    if tip == published:
        return tip, f'{app} {tip[:10]} is already released, but {reason}.'
    for sha in older(repo, tip, published):
        if result(repo, sha) == 'passed':
            return sha, f'{app} {tip[:10]} is on hold: {reason}. Using {sha[:10]}, the newest version that passed.'
    if not published:
        raise SystemExit(f'{app} has no version that passed its tests: {reason}.')
    return published, f'{app} {tip[:10]} is on hold: {reason}. Keeping the released version, {published[:10]}.'
