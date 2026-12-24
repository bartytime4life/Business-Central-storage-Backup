"""Publish a new suite release when an app has a newer main commit that passed its checks."""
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


def checks(repo, sha):
    """Why this commit can't be released yet, or None when every check on it passed."""
    found = json.loads(output('gh', 'api', f'repos/{OWNER}/{repo}/actions/runs?head_sha={sha}&branch=main&per_page=100'))
    # Copying docs to an app's wiki, or GitHub's own page builds, say nothing about the app.
    newest = {run['path']: run for run in sorted(found['workflow_runs'], key=lambda run: run['id'])
              if run['path'].startswith('.github/workflows/') and run['path'] != '.github/workflows/wiki.yml'}
    if not newest:
        return 'has no checks yet'
    if any(run['status'] != 'completed' for run in newest.values()):
        return 'is still being checked'
    failed = [run['name'] for run in newest.values() if run['conclusion'] not in ('success', 'skipped', 'neutral')]
    return 'failed ' + ', '.join(sorted(failed)) if failed else None


def tested(heads, released):
    """The newest commit of each app that passed, and notes on the ones held back."""
    commits, held = {}, []
    for app, sha in heads.items():
        # This repository's own tests run in main(), just before the build.
        problem = None if app == APPS[0] or sha == released.get(app) else checks(REPOS[app], sha)
        if problem:
            if app not in released:
                raise SystemExit(f'{app} {sha[:10]} {problem}, and no earlier release to use instead.')
            held.append(f'{app} stays at {released[app][:10]}, because {sha[:10]} {problem}.')
            sha = released[app]
        commits[app] = sha
    return commits, held


def main():
    if os.environ.get('GITHUB_REPOSITORY') != CENTRAL or os.environ.get('GITHUB_REF') != 'refs/heads/main':
        raise SystemExit('Run from the Central Storage main branch on GitHub Actions.')
    heads = revisions()
    if heads[APPS[0]] != output('git', 'rev-parse', 'HEAD'):
        print('A newer Central Storage push superseded this run.')
        return
    releases = json.loads(output('gh', 'api', f'repos/{CENTRAL}/releases?per_page=10'))
    latest = next((r for r in releases if not r['draft'] and not r['prerelease']), None)
    released = {}
    if latest and 'versions.json' in {a['name'] for a in latest['assets']}:
        released = json.loads(output('gh', 'release', 'download', latest['tag_name'], '--repo', CENTRAL,
                                     '--pattern', 'versions.json', '--output', '-'))
    commits, held = tested(heads, released)
    for note in held:
        print(note)
    key = hashlib.sha256(json.dumps(commits, sort_keys=True).encode()).hexdigest()
    marker = f'<!-- suite-revisions {key} -->'
    files = {demo_kit.NAME, 'BusinessSuiteSetup.exe', 'BusinessSuiteUpdate.zip', 'SHA256SUMS.txt', 'versions.json'}
    if (latest and marker in (latest['body'] or '') and
            files <= {a['name'] for a in latest['assets'] if a['state'] == 'uploaded'}):
        print('Every tested revision is already published.', latest['html_url'])
        return
    subprocess.run([sys.executable, '-m', 'unittest'], check=True)
    for name in ('test_updater.py', 'test_demo_kit.py', 'test_publish.py'):
        subprocess.run([sys.executable, 'suite/' + name], check=True)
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
        ''.join(f'\n{note}\n' for note in held) + '\n' + marker + '\n', encoding='utf8')
    subprocess.run(['gh', 'release', 'create', tag, exe, sums, manifest, package, kit, '--repo', CENTRAL,
                    '--target', commits[APPS[0]], '--latest', '--title', f'Business Suite for Windows · Build {number}',
                    '--notes-file', notes], check=True)


if __name__ == '__main__':
    main()
