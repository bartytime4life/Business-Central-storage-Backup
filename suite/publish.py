"""Publish a new suite release only when the set of tested app versions changes."""
import hashlib
import os
import json
import subprocess
import sys
from pathlib import Path

from build import APPS, BASE, build
from tested import OWNER, choose, output

REPOS = dict(zip(APPS, (
    'Business-Central-storage-Backup', 'Operations', 'Sales', 'purchasing-manager',
    'Accounting', 'bartytime4life-Shipping---Receiving', 'Workflow', 'production-demand-desk'
), strict=True))
CENTRAL = f'{OWNER}/{REPOS[APPS[0]]}'


def revisions():
    result = {}
    for app, repo in REPOS.items():
        url = f'https://github.com/{OWNER}/{repo}.git'
        result[app] = output('git', 'ls-remote', '--exit-code', url, 'refs/heads/main').split()[0]
    return result


def latest_release():
    # The release list is not in publishing order, so ask for the latest one.
    if not json.loads(output('gh', 'api', f'repos/{CENTRAL}/releases?per_page=1')):
        return None, {}
    latest = json.loads(output('gh', 'api', f'repos/{CENTRAL}/releases/latest'))
    asset, = [a for a in latest['assets'] if a['name'] == 'versions.json']
    versions = output('gh', 'api', '-H', 'Accept: application/octet-stream',
                      f"repos/{CENTRAL}/releases/assets/{asset['id']}")
    return latest, json.loads(versions)


def select(tips, published):
    """Pick each app's version. Central Storage is tested by this run before it is packaged."""
    commits, notes = {APPS[0]: tips[APPS[0]]}, []
    for app in APPS[1:]:
        commits[app], note = choose(app, REPOS[app], tips[app], published.get(app))
        if note:
            notes.append(note)
            print(f'::warning title=Update on hold::{note}')
    if notes and os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf8') as summary:
            summary.write('### Versions on hold\n\n' + ''.join(f'- {note}\n' for note in notes))
    return commits, notes


def main():
    if sys.argv[1:] == ['--check']:
        commits, _ = select(revisions(), latest_release()[1])
        print(json.dumps(commits, indent=2))
        return
    if os.environ.get('GITHUB_REPOSITORY') != CENTRAL or os.environ.get('GITHUB_REF') != 'refs/heads/main':
        raise SystemExit('Run from the Central Storage main branch on GitHub Actions.')
    tips = revisions()
    if tips[APPS[0]] != output('git', 'rev-parse', 'HEAD'):
        print('A newer Central Storage push superseded this run.')
        return
    latest, published = latest_release()
    commits, held = select(tips, published)
    key = hashlib.sha256(json.dumps(commits, sort_keys=True).encode()).hexdigest()
    marker = f'<!-- suite-revisions {key} -->'
    files = {'BusinessSuiteSetup.exe', 'BusinessSuiteUpdate.zip', 'SHA256SUMS.txt', 'versions.json'}
    if (latest and marker in (latest['body'] or '') and
            files <= {a['name'] for a in latest['assets'] if a['state'] == 'uploaded'}):
        print('Every version that can be released is already published.', latest['html_url'])
        return
    for tests in (['suite/test_updater.py'], ['suite/test_tested.py'], ['-m', 'unittest']):
        subprocess.run([sys.executable, *tests], check=True)
    for app in APPS[1:]:
        path = BASE.parent / app
        path.mkdir()
        url = f'https://github.com/{OWNER}/{REPOS[app]}.git'
        # No checkout or execution of code from companion repositories.
        subprocess.run(['git', 'init', '-q', path], check=True)
        subprocess.run(['git', '-C', path, 'fetch', '--quiet', '--depth=1', url,
                        commits[app] + ':refs/remotes/origin/main'], check=True)
    dist = BASE / 'dist'
    exe = dist / 'BusinessSuiteSetup.exe'
    build(exe)
    package = dist / 'BusinessSuiteUpdate.zip'
    # CI guard exits after the executable verifies and extracts its payload.
    check = subprocess.run([exe, '/quiet'], capture_output=True, timeout=60,
                           env=dict(os.environ, CI='true'))
    if check.returncode != 1 or b'Backup setup is disabled' not in check.stderr:
        raise RuntimeError(f'Installer preflight failed: {check.stderr!r}')
    manifest = dist / 'versions.json'
    manifest.write_text(json.dumps(commits, indent=2) + '\n', encoding='utf8')
    sums = dist / 'SHA256SUMS.txt'
    sums.write_text(''.join(f'{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n'
                            for f in (exe, manifest, package)), encoding='ascii')
    if revisions()[APPS[0]] != commits[APPS[0]]:
        print('A newer Central Storage push superseded this build.')
        return
    notes = dist / 'notes.md'
    notes.write_text(
        'Download **BusinessSuiteSetup.exe** below and run it on Windows. Internet access is needed '
        'for missing dependencies. This build is unsigned. Open **Start > Business Suite** after setup. '
        'Automatic updates are enabled for this Windows account. The ZIP is for the updater only.\n\n### Included versions\n\n' +
        ''.join(f'- {app} [{sha[:10]}](https://github.com/{OWNER}/{REPOS[app]}/commit/{sha})\n'
                for app, sha in commits.items()) +
        ('\n### Versions on hold\n\n' + ''.join(f'- {note}\n' for note in held) if held else '') +
        '\n' + marker + '\n', encoding='utf8')
    number = os.environ['GITHUB_RUN_NUMBER']
    tag = f"suite-{number}-{os.environ['GITHUB_RUN_ATTEMPT']}-{key[:10]}"
    subprocess.run(['gh', 'release', 'create', tag, exe, sums, manifest, package, '--repo', CENTRAL,
                    '--target', commits[APPS[0]], '--latest', '--title', f'Business Suite for Windows · Build {number}',
                    '--notes-file', notes], check=True)


if __name__ == '__main__':
    main()
