import re, subprocess, sys, time, urllib.request
from datetime import datetime
from pathlib import Path

# Cached .pyc files would show up as changes in git and block syncing between laptops.
sys.dont_write_bytecode = True
import build_site

BASE = Path(__file__).resolve().parent
REPO_ROOT = BASE.parent

RETRY_SECONDS = 60          # wait between publish attempts after a failure
LIVE_TIMEOUT = 15 * 60      # how long to wait for the website to show the new page
LIVE_POLL = 15


def say(*parts):
    print(datetime.now().strftime('%H:%M:%S'), *parts, flush=True)


def run_git(args, timeout=1200):
    try:
        return subprocess.run(
            ['git'] + args,
            cwd=REPO_ROOT,
            text=True,
            encoding='utf-8',
            errors='replace',
            capture_output=True,
            timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 1, '', f'timed out after {timeout} seconds')


def problem(what, r):
    say(what, (r.stdout + r.stderr).strip())


def ahead_behind():
    """(commits not uploaded yet, commits on GitHub we do not have), or None on error."""
    r = run_git(['rev-list', '--left-right', '--count', 'HEAD...origin/main'])
    if r.returncode != 0:
        problem('Could not compare with GitHub:', r)
        return None
    ahead, behind = r.stdout.split()
    return int(ahead), int(behind)


def sync():
    """
    Bring in updates published from another laptop.
    Returns False only when it is unsafe to process new files.
    """
    r = run_git(['fetch', 'origin', 'main'])
    if r.returncode != 0:
        problem('WARNING: could not check GitHub for updates, continuing:', r)
        return True
    counts = ahead_behind()
    if counts is None:
        return False
    ahead, behind = counts
    if behind == 0:
        return True
    if ahead == 0:
        r = run_git(['merge', '--ff-only', 'origin/main'])
        if r.returncode == 0:
            say(f'Downloaded {behind} update(s) published from another laptop.')
            return True
        problem('Could not download updates from the other laptop:', r)
    else:
        say('This laptop and GitHub both have updates the other is missing.')
    say('PAUSED: new files are not processed until this is sorted out.')
    return False


def git_push(date):
    """Commit anything new and upload everything not uploaded yet. True when GitHub has it."""
    # Incoming holds files still waiting to be processed, so it is never committed.
    r = run_git(['add', '-A', '--', '.', ':(exclude)free_tv_dashboard/Incoming'])
    if r.returncode != 0:
        problem('Git add error:', r)
        return False

    r = run_git(['commit', '-m', f'Update dashboard {date}'])
    combined = (r.stdout + r.stderr).lower()
    nothing_new = 'nothing to commit' in combined or 'nothing added to commit' in combined
    if r.returncode != 0 and not nothing_new:
        problem('Git commit error:', r)
        return False

    # Always push: an earlier commit may have failed to upload.
    say('Uploading to GitHub (this can take several minutes)...')
    r = run_git(['push', 'origin', 'main'])
    if r.returncode != 0:
        problem('Git push error:', r)
        return False
    return True


def site_url():
    r = run_git(['remote', 'get-url', 'origin'])
    m = re.search(r'github\.com[/:]([^/]+)/(.+?)(?:\.git)?/?$', r.stdout.strip())
    return f'https://{m.group(1).lower()}.github.io/{m.group(2)}/' if m else None


def is_live(url):
    """True when the public page is identical to the one built on this laptop."""
    req = urllib.request.Request(f'{url}?t={int(time.time())}', headers={'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=20) as resp:
        online = resp.read()
    local = build_site.PUBLIC_INDEX.read_bytes()
    return online.replace(b'\r\n', b'\n') == local.replace(b'\r\n', b'\n')


def wait_until_live(date):
    url = site_url()
    if not url:
        say('Uploaded to GitHub, but could not work out the website address to check it.')
        return False
    say('Uploaded. Waiting for GitHub to update the website...')
    deadline = time.monotonic() + LIVE_TIMEOUT
    error = None
    while time.monotonic() < deadline:
        try:
            if is_live(url):
                say(f'LIVE: the website now shows {date}.  {url}')
                return True
            error = None
        except OSError as e:
            error = e
        time.sleep(LIVE_POLL)
    say('NOT LIVE YET: GitHub has your update, but the website still shows the old page.')
    if error:
        say('Last error while checking the website:', error)
    say('This is usually a delay at GitHub; it should appear by itself.')
    say('Check https://www.githubstatus.com and the Actions tab of your repository.')
    return False


def latest_date():
    return build_site.read_meta().get('latest_date')


def publish():
    date = latest_date()
    if not git_push(date):
        say(f'NOT PUBLISHED. Trying again in {RETRY_SECONDS} seconds.')
        return False
    wait_until_live(date)
    return True


def unfinished_work():
    """True if a previous run left changes that never reached GitHub."""
    r = run_git(['status', '--porcelain', '--', '.', ':(exclude)free_tv_dashboard/Incoming'])
    if r.returncode != 0:
        problem('Git status error:', r)
        return False
    if r.stdout.strip():
        return True
    counts = ahead_behind()
    return bool(counts and counts[0])


def main():
    print('Dashboard watcher starting. Checking GitHub first...', flush=True)
    build_site.ensure()
    synced = sync()
    pending = synced and unfinished_work()
    if pending:
        say('Found an earlier update that was never uploaded. Publishing it now.')

    print('Dashboard watcher running.')
    print('Drop 5 CSVs + 2 screenshots into:', BASE / 'Incoming')
    print('Press Ctrl+C to stop.', flush=True)

    last = None
    while True:
        try:
            if pending:
                pending = not publish()
                if pending:
                    time.sleep(RETRY_SECONDS)
                    synced = sync()
                continue

            batch, msg = build_site.find_batch()
            if batch:
                # The other laptop may have published since this one started.
                synced = sync()
                if not synced:
                    time.sleep(RETRY_SECONDS)
                    continue
                ok, msg = build_site.process_once()
                if ok:
                    say(f'Processed {latest_date()} on this laptop. Not online yet.')
                    pending = True
                    last = None
                    continue
            if msg != last:
                say(msg)
                last = msg
            time.sleep(5)
        except KeyboardInterrupt:
            break
        except Exception as e:
            say('ERROR:', e)
            time.sleep(10)


if __name__ == '__main__':
    main()
