"""Publish a new suite release only when the set of main commits changes."""
import hashlib
import os
import json
import subprocess
import sys
from pathlib import Path

import demo_kit
from build import APPS, BASE, build, legacy_versions
from updater import OWNER, REPOS

CENTRAL = f'{OWNER}/{REPOS[APPS[0]]}'


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def revisions():
    result = {}
    for app, repo in REPOS.items():
        url = f'https://github.com/{OWNER}/{repo}.git'
        result[app] = output('git', 'ls-remote', '--exit-code', url, 'refs/heads/main').split()[0]
    return result


def passed(repo, commit):
    """Whether every GitHub workflow run for this push has finished successfully."""
    root = f'repos/{OWNER}/{repo}'
    reply = json.loads(output('gh', 'api', f'{root}/actions/runs?event=push&head_sha={commit}&per_page=100'))
    newest = {}
    for run in sorted(reply['workflow_runs'], key=lambda r: r['id']):
        # Publishing documentation says nothing about whether the app works.
        if run['path'] != '.github/workflows/wiki.yml':
            newest[run['path']] = run
    if newest:
        return all(r['status'] == 'completed' and r['conclusion'] in ('success', 'neutral', 'skipped')
                   for r in newest.values())
    # Without a run, either the checks have not started or the app has none to wait for.
    tree = json.loads(output('gh', 'api', f'{root}/git/trees/{commit}?recursive=1'))
    return not any(f['path'].startswith('.github/workflows/') for f in tree['tree'])


def released(release):
    """The commits in a published release."""
    if not release or not any(a['name'] == 'versions.json' for a in release['assets']):
        return {}
    return json.loads(output('gh', 'release', 'download', release['tag_name'], '--repo', CENTRAL,
                             '--pattern', 'versions.json', '--output', '-'))


def choose(heads, previous, ready=passed):
    """Keep an app at its released version until the checks on its newest commit pass."""
    commits, waiting = dict(heads), []
    for app in APPS[1:]:
        if heads[app] == previous.get(app) or ready(REPOS[app], heads[app]):
            continue
        waiting.append(app)
        commits[app] = previous.get(app)
    return commits, waiting


def main():
    if os.environ.get('GITHUB_REPOSITORY') != CENTRAL or os.environ.get('GITHUB_REF') != 'refs/heads/main':
        raise SystemExit('Run from the Central Storage main branch on GitHub Actions.')
    heads = revisions()
    if heads[APPS[0]] != output('git', 'rev-parse', 'HEAD'):
        print('A newer Central Storage push superseded this run.')
        return
    releases = json.loads(output('gh', 'api', f'repos/{CENTRAL}/releases?per_page=10'))
    latest = next((r for r in releases if not r['draft'] and not r['prerelease']), None)
    commits, waiting = choose(heads, released(latest))
    for app in waiting:
        print(f'{app} {heads[app][:10]} has not passed its checks. Keeping {(commits[app] or "nothing")[:10]}.')
    if not all(commits.values()):
        print('An app has no released version to keep. The next check will try again.')
        return
    key = hashlib.sha256(json.dumps(commits, sort_keys=True).encode()).hexdigest()
    marker = f'<!-- suite-revisions {key} -->'
    files = {demo_kit.NAME, 'BusinessSuiteSetup.exe', 'BusinessSuiteUpdate.zip', 'SHA256SUMS.txt', 'versions.json'}
    if (latest and marker in (latest['body'] or '') and
            files <= {a['name'] for a in latest['assets'] if a['state'] == 'uploaded'}):
        print('Nothing new is ready to publish.', latest['html_url'])
        return
    subprocess.run([sys.executable, 'suite/test_publish.py'], check=True)
    subprocess.run([sys.executable, 'suite/test_updater.py'], check=True)
    subprocess.run([sys.executable, 'suite/test_demo_kit.py'], check=True)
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
    kit = dist / demo_kit.NAME
    folders = {app: BASE.parent / app for app in APPS[1:]}
    folders[APPS[0]] = BASE
    demo_kit.build_kit(kit, commits, folders)
    # CI guard exits after the executable verifies and extracts its payload.
    check = subprocess.run([exe, '/quiet'], capture_output=True, timeout=60,
                           env=dict(os.environ, CI='true'))
    if check.returncode != 1 or b'Backup setup is disabled' not in check.stderr:
        raise RuntimeError(f'Installer preflight failed: {check.stderr!r}')
    manifest = dist / 'versions.json'
    manifest.write_text(json.dumps(commits, indent=2) + '\n', encoding='utf8')
    sums = dist / 'SHA256SUMS.txt'
    sums.write_text(''.join(f'{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n'
                            for f in (exe, manifest, package, kit)), encoding='ascii')
    if revisions() != heads:
        print('A source changed during the build. The next check will build the newer revisions.')
        return
    number = os.environ['GITHUB_RUN_NUMBER']
    bootstrap = hashlib.sha256(json.dumps(legacy_versions(commits), sort_keys=True).encode()).hexdigest()
    tag = f"suite-{number}-{os.environ['GITHUB_RUN_ATTEMPT']}-{bootstrap[:10]}"
    notes = dist / 'notes.md'
    notes.write_text(
        f'**[Download the customer demo kit (ZIP)](https://github.com/{CENTRAL}/releases/download/{tag}/{demo_kit.NAME})** '
        '— Extract the ZIP and open **Start here.html** for 11 offline demos, screenshots and printable briefs. '
        'No installation required.\n\n'
        'Download **BusinessSuiteSetup.exe** below and run it on Windows. Internet access is needed '
        'for missing dependencies. This build is unsigned. Open **Start > Business Suite** after setup. '
        'Run this installer once to add Maintenance to an existing suite. '
        'Automatic updates are enabled for this Windows account. BusinessSuiteUpdate.zip is for the updater only.\n\n### Included versions\n\n' +
        ''.join(f'- {app} [{sha[:10]}](https://github.com/{OWNER}/{REPOS[app]}/commit/{sha})\n'
                for app, sha in commits.items()) +
        ''.join(f'\nA newer {app} is waiting for its checks to pass.\n' for app in waiting) + '\n' + marker + '\n', encoding='utf8')
    subprocess.run(['gh', 'release', 'create', tag, exe, sums, manifest, package, kit, '--repo', CENTRAL,
                    '--target', commits[APPS[0]], '--latest', '--title', f'Business Suite for Windows · Build {number}',
                    '--notes-file', notes], check=True)


if __name__ == '__main__':
    main()
