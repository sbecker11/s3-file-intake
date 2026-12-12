"""Ops scripts for mini1: GitHub Pages publishing, the weekly run guard, and the launchd plist."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PLIST = ROOT / "ops" / "launchd" / "com.spexture.s3-file-intake.weekly.plist"
GIT = shutil.which("git")

pytestmark = pytest.mark.skipif(GIT is None or shutil.which("bash") is None, reason="needs git and bash")


def _run(args, cwd, env=None, check=True):
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=check)  # noqa: S603


def _git(cwd, *args):
    return _run([GIT, "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd)


@pytest.fixture
def repo(tmp_path):
    """A clone with scripts/publish_report.sh and a site/, pushing to a local bare 'origin'."""
    origin = tmp_path / "origin.git"
    _run([GIT, "init", "-q", "--bare", str(origin)], tmp_path)
    work = tmp_path / "work"
    (work / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "publish_report.sh", work / "scripts")
    (work / "README.md").write_text("main branch\n")
    _git(work.parent, "init", "-q", "-b", "main", str(work))
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "init")
    _git(work, "remote", "add", "origin", str(origin))
    _git(work, "push", "-q", "origin", "main")
    (work / "site").mkdir()
    (work / "site" / "index.html").write_text("<!DOCTYPE html>v1")
    (work / "site" / "data.json").write_text("{}")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    return work, origin, env


def _pages_files(origin):
    out = _run([GIT, "--git-dir", str(origin), "ls-tree", "--name-only", "gh-pages"], origin).stdout.split()
    return set(out)


def test_publish_creates_gh_pages_then_updates_it(repo):
    work, origin, env = repo
    r = _run(["bash", "scripts/publish_report.sh"], work, env)
    assert "Published" in r.stdout
    assert _pages_files(origin) == {".nojekyll", "index.html", "data.json"}
    # README from main must not leak into gh-pages, and main is untouched
    assert _run([GIT, "branch", "--show-current"], work).stdout.strip() == "main"

    r = _run(["bash", "scripts/publish_report.sh"], work, env)
    assert "unchanged" in r.stdout

    (work / "site" / "index.html").write_text("<!DOCTYPE html>v2")
    _run(["bash", "scripts/publish_report.sh"], work, env)
    shown = _run([GIT, "--git-dir", str(origin), "show", "gh-pages:index.html"], origin).stdout
    assert shown.endswith("v2")
    log = _run([GIT, "--git-dir", str(origin), "log", "--oneline", "gh-pages"], origin).stdout.splitlines()
    assert len(log) == 2
    assert _run([GIT, "worktree", "list"], work).stdout.count("\n") == 1  # temporary worktree removed


def test_publish_requires_report(repo):
    work, _, env = repo
    (work / "site" / "index.html").unlink()
    r = _run(["bash", "scripts/publish_report.sh"], work, env, check=False)
    assert r.returncode == 1 and "make report" in r.stderr


def test_weekly_run_skips_after_recent_success(tmp_path):
    state = tmp_path / "state" / "s3-file-intake"
    state.mkdir(parents=True)
    (state / "last_success").write_text(str(int(time.time()) - 2 * 86400))
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state"), "PATH": "/usr/bin:/bin"}
    r = _run(["bash", str(ROOT / "scripts" / "weekly_run.sh")], tmp_path, env)
    assert "skipping" in r.stdout and "2 day(s)" in r.stdout


def test_weekly_run_sends_heartbeat_when_skipping(tmp_path):
    """A fake aws CLI records the put-metric-data call the dead-man alarm depends on."""
    state = tmp_path / "state" / "s3-file-intake"
    state.mkdir(parents=True)
    (state / "last_success").write_text(str(int(time.time()) - 3 * 86400))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "aws_calls"
    fake = bin_dir / "aws"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\n')
    fake.chmod(0o755)
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state"), "PATH": f"{bin_dir}:/usr/bin:/bin", "STAGE": "dev"}
    _run(["bash", str(ROOT / "scripts" / "weekly_run.sh")], tmp_path, env)
    line = calls.read_text()
    assert "put-metric-data" in line and "--metric-name LastSuccessAgeDays" in line
    assert "--value 3" in line and "Stage=dev" in line


def test_launchd_plist():
    data = plistlib.loads(PLIST.read_bytes())
    assert data["Label"] == "com.spexture.s3-file-intake.weekly" == PLIST.stem
    assert data["ProgramArguments"][:2] == ["/bin/zsh", "-lc"]
    assert "__REPO__/scripts/weekly_run.sh" in data["ProgramArguments"][2]
    assert data["StartCalendarInterval"] == {"Hour": 3, "Minute": 17}  # daily: heartbeat + 6-day guard
    assert data["RunAtLoad"] is True
    assert data["StandardOutPath"].startswith("__HOME__/Library/Logs/s3-file-intake/")


@pytest.mark.parametrize("script", ["scripts/publish_report.sh", "scripts/weekly_run.sh", "generator/run.sh"])
def test_scripts_parse_and_are_executable(script):
    path = ROOT / script
    assert os.access(path, os.X_OK)
    _run(["bash", "-n", str(path)], ROOT)
