"""Release-pin dispatches: ancestry alone decides, and only for a real pin.

The release script pins its target on a ``release-pin/<sha>`` branch and
dispatches the worker gates from that ref, so main moving during the deploy
is the expected case there (#9768). The main-currency guard therefore gets
an ancestor-only mode for those runs - but only when the ref the workflow
actually ran on is the pin branch and its tip is exactly the target. Every
other dispatch (a manual run, a mistyped ref) keeps the #5895 rule: a moved
app path stops the gate. The verdict comes from the same ``evaluate`` the
gates call, with the repository and path reads injected, plus one CLI pass
over a tiny real repository.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/main_currency_guard.py"

spec = importlib.util.spec_from_file_location("main_currency_guard", SCRIPT)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

TARGET = "a" * 40
MAIN = "b" * 40
ELSEWHERE = "c" * 40
PIN_REF = "release-pin/" + TARGET[:10]
APP_PATHS = ["apps/padiem-chat", "packages"]


def _dispatch(ref_name: str, branch_tip: str, *, target: str = TARGET) -> bool:
    return guard.is_release_pin_dispatch(ref_name, target, branch_tip)


def test_pin_dispatch_needs_the_pin_ref_and_the_exact_tip() -> None:
    assert _dispatch(PIN_REF, TARGET)
    # The input alone never claims the pin path.
    assert not _dispatch(PIN_REF, MAIN)
    assert not _dispatch(PIN_REF, "")
    assert not _dispatch("main", TARGET)
    assert not _dispatch("someone/release-pin/main", TARGET)
    assert not _dispatch("release-pin", TARGET)
    assert not _dispatch("Release-Pin/x", TARGET)


def _verdict(capsys, *, ref_name: str, branch_tip: str, merge_base: str,
             path_changed: bool, target: str = TARGET, main: str = MAIN):
    diff_reads = {"count": 0}

    def transport(_target, _main, *, repo, token, api):
        return merge_base

    def diff(_target, _main, _paths):
        diff_reads["count"] += 1
        return path_changed

    rc = guard.evaluate(
        target, main, APP_PATHS, repo="owner/repo", token="synthetic-token",
        api="https://api.example.invalid", transport=transport, diff=diff,
        ancestor_only=_dispatch(ref_name, branch_tip, target=target),
    )
    return rc, capsys.readouterr().out, diff_reads["count"]


def test_pin_dispatch_passes_on_ancestry_even_when_app_paths_moved(capsys) -> None:
    rc, out, diff_reads = _verdict(
        capsys, ref_name=PIN_REF, branch_tip=TARGET,
        merge_base=TARGET, path_changed=True,
    )
    assert rc == 0
    assert "MAIN_CURRENCY=PASS basis=ancestor" in out
    # Ancestor-only never reads the shipped paths, so a moved path cannot
    # stop a run the release script pinned and dispatched itself.
    assert diff_reads == 0


def test_pin_dispatch_still_stops_when_the_target_is_not_on_main(capsys) -> None:
    rc, out, _ = _verdict(
        capsys, ref_name=PIN_REF, branch_tip=TARGET,
        merge_base=ELSEWHERE, path_changed=True,
    )
    assert rc == 1
    assert "MAIN_CURRENCY=FAIL basis=target_not_current_on_main:not_on_main" in out


def test_non_pin_ref_keeps_the_app_path_rule(capsys) -> None:
    rc, out, diff_reads = _verdict(
        capsys, ref_name="main", branch_tip=TARGET,
        merge_base=TARGET, path_changed=True,
    )
    assert rc == 1
    assert "MAIN_CURRENCY=FAIL basis=app_path_changed_since_target" in out
    assert diff_reads == 1


def test_pin_ref_with_a_stale_tip_falls_back_to_the_app_path_rule(capsys) -> None:
    # The ref claims pin but its tip is not the target: not a verified pin
    # dispatch, so the ordinary #5895 rule decides and the moved path stops it.
    rc, out, diff_reads = _verdict(
        capsys, ref_name=PIN_REF, branch_tip=MAIN,
        merge_base=TARGET, path_changed=True,
    )
    assert rc == 1
    assert "MAIN_CURRENCY=FAIL basis=app_path_changed_since_target" in out
    assert diff_reads == 1


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=test@example.invalid",
         "-c", "user.name=Test", *args],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def test_cli_pin_dispatch_passes_with_main_ahead_and_app_path_moved(
    tmp_path, monkeypatch, capsys,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    app_file = repo / "apps/padiem-chat" / "worker.mjs"
    app_file.parent.mkdir(parents=True)
    app_file.write_text("one\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "target")
    target = _git(repo, "rev-parse", "HEAD")
    pin_ref = "release-pin/" + target[:10]
    _git(repo, "branch", pin_ref)
    app_file.write_text("two\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "main moves the app path")

    def fake_urlopen(request, timeout=None):
        return _FakeResponse({"merge_base_commit": {"sha": target}})

    monkeypatch.setattr(guard.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-token")
    monkeypatch.chdir(repo)

    rc = guard.main([
        "--target", target, "--main-ref", "main",
        "--ref-name", pin_ref, "--branch-tip", target,
        "--path", "apps/padiem-chat", "--path", "packages",
    ])
    captured = capsys.readouterr()
    assert rc == 0
    assert "MAIN_CURRENCY=PASS basis=ancestor" in captured.out
    assert "MAIN_CURRENCY_RELEASE_PIN=verified" in captured.err

    # The same repository and the same moved path stop a non-pin dispatch:
    # ancestry alone is a pin-only allowance, never a general weakening.
    rc = guard.main([
        "--target", target, "--main-ref", "main",
        "--ref-name", "main", "--branch-tip", target,
        "--path", "apps/padiem-chat", "--path", "packages",
    ])
    captured = capsys.readouterr()
    assert rc == 1
    assert "MAIN_CURRENCY=FAIL basis=app_path_changed_since_target" in captured.out
