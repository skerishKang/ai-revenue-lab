"""Plan Chat Worker releases from the versions currently serving traffic."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".github/scripts"))
from cloudflare_served_version import ServedVersionResolutionError, resolve_served_version_id
from hosted_post_deploy_check import CHAT_ORIGIN, local_stamps


REPO = "skerishKang/ai-revenue-lab"
SHA_RE = re.compile(r"[0-9a-f]{40}")
# The live screen stamps every local asset reference with ?v=<sha8> of the
# release commit (release_chat.ps1). It is the served-asset SHA an active
# version without a Git annotation can be checked against.
SERVED_ASSET_STAMP_URL = CHAT_ORIGIN + "/"
ASSET_STAMP_RE = re.compile(r"[0-9a-f]{8}")
VARIABLE_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
WORKFLOW_WAIT = 65 * 60  # Includes the production jobs and time in the runner queue.
COMMAND_TIMEOUT = 60
# GitHub reads that fail for a moment (5xx, dropped connection, secondary rate limit)
# are tried again after a growing pause, at most five times. Definite answers
# (401, 404, 422 ...) stop at once.
RETRY_DELAYS = (2, 4, 8, 16, 30)
# A dispatch that may or may not have been accepted is looked up, never re-sent blindly:
# the run needs a moment to appear in the listing. Right after dispatch the
# listing can answer 404 (or come back empty) while the run is still being
# created -- the 2026-12-10 Worker deploy stopped exactly there, then the
# run appeared seconds later and succeeded alone. So a 404 from the listing
# means "not yet visible", not "failed": keep looking every
# RUN_LOOKUP_INTERVAL_SECONDS until RUN_LOOKUP_TIMEOUT_SECONDS has passed,
# then fail with that same 404. Every other error keeps stopping at once. The
# run-detail read in ``wait`` shares this bound: right after dispatch the
# receipt can carry the run id while the detail read still answers 404
# (release 555 stopped on exactly that first detail read).
SETTLE_SECONDS = 15
RUN_LOOKUP_INTERVAL_SECONDS = 5  # tier-limit-keep: 3 listing recheck cadence while a dispatched run becomes visible
RUN_LOOKUP_TIMEOUT_SECONDS = 90  # tier-limit-keep: 3 bound for a dispatched run to appear in listings before failing
# One paused retry for the read-only Wrangler versions view (never for a deploy).
VERSIONS_VIEW_RETRY_DELAY = 15
# Runs that started this long before the dispatch still count as "already started".
STARTED_WINDOW = 600
# The GitHub CLI, so a test can stand a fake in for it.
GH = ("gh",)
SLEEP = time.sleep
CP_ROOT = "packages/padiem-control-plane"
STT_ROOT = "apps/padiem-voice-stt"
CHAT_ROOT = "apps/padiem-chat"
WRANGLER_VERSION_FILE = Path(__file__).resolve().parent / "wrangler-version.txt"
WRANGLER_VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


@dataclass(frozen=True)
class Worker:
    name: str
    paths: tuple[str, ...]
    message_prefix: str = ""


STT = Worker("padiem-voice-stt", (
    f"{STT_ROOT}/wrangler.toml", f"{STT_ROOT}/pyproject.toml", f"{STT_ROOT}/uv.lock",
    f"{STT_ROOT}/scripts/build_worker_dependencies.py",
    f"{STT_ROOT}/worker.py", f"{STT_ROOT}/voice_stt_contract.py", f"{STT_ROOT}/voice_stt_caller_auth.py",
), "PADIEM private Mode1 STT ")
GRANT = Worker("padiem-control-plane-engine-admission", (
    f"{CP_ROOT}/wrangler.engine-admission-authority.jsonc", f"{CP_ROOT}/pyproject.toml",
    f"{CP_ROOT}/engine_admission_authority_worker.py", f"{CP_ROOT}/internal_rpc_ingress.py",
    f"{CP_ROOT}/service_id_replay.py", f"{CP_ROOT}/padiem_control_plane/",
), "PADIEM Mode1 CP grant ")
EDGE = Worker("padiem-chat", (
    # The build stages the entire app and both static asset trees. It installs
    # the four local packages declared in pylock.toml via their setuptools roots.
    f"{CHAT_ROOT}/wrangler.toml", f"{CHAT_ROOT}/worker.py", f"{CHAT_ROOT}/app/", f"{CHAT_ROOT}/static/",
    f"{CHAT_ROOT}/pyproject.toml", f"{CHAT_ROOT}/pylock.toml", f"{CHAT_ROOT}/uv.lock",
    f"{CHAT_ROOT}/scripts/build_b66_worker_dependencies.py", "apps/padiem-council-apps/static/",
    "apps/korean-ai-code-agent/pyproject.toml", "apps/korean-ai-code-agent/src/",
    "apps/padiem-ai-engine/clients/python/pyproject.toml",
    "apps/padiem-ai-engine/clients/python/padiem_ai_engine_client/",
    "packages/padiem-ai-core/pyproject.toml", "packages/padiem-ai-core/padiem_ai_core/",
    f"{CP_ROOT}/pyproject.toml", f"{CP_ROOT}/padiem_control_plane/",
), "PADIEM Chat edge ")


@dataclass(frozen=True)
class Stage:
    workflow: str
    mode: str
    confirmation: str
    job: str
    workers: tuple[Worker, ...]


VOICE_STAGE = Stage(
    "padiem-voice-mode1-production-release.yml", "activate",
    "ACTIVATE_PADIEM_MODE1_PRIVATE_STT_FROM_EXACT_MAIN", "activate", (STT, GRANT),
)
EDGE_STAGE = Stage(
    "b62-production-code-deploy-gate.yml", "deploy_production_code",
    "DEPLOY_B62_PRODUCTION_CODE_FROM_EXACT_MAIN", "deploy-production-code", (EDGE,),
)
STAGES = (VOICE_STAGE, EDGE_STAGE)


class ReleaseError(RuntimeError):
    """A bounded message safe for the release transcript."""


def pinned_wrangler_version(path: Path | None = None) -> str:
    source = Path(path) if path else WRANGLER_VERSION_FILE
    try:
        value = source.read_text(encoding="utf-8").strip()
    except OSError:
        raise ReleaseError("WRANGLER_VERSION_FAIL: pinned wrangler version file is missing") from None
    if not WRANGLER_VERSION_RE.fullmatch(value):
        raise ReleaseError("WRANGLER_VERSION_FAIL: pinned wrangler version is malformed")
    return value


WRANGLER_START_MESSAGE = "WRANGLER_START_FAIL: wrangler가 켜지지 않음"
WRANGLER_TIMEOUT_MESSAGE = "WRANGLER_TIMEOUT: wrangler가 제한 시간 안에 답하지 않음"


def wrangler_version_message(version: str) -> str:
    return f"WRANGLER_VERSION_FAIL: wrangler 판이 다름 (required {version})"


def _probe(argv: list[str], *, cwd: Path | None, timeout: int) -> str:
    try:
        proc = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=cwd, timeout=timeout, text=True, encoding="utf-8", errors="replace", check=False,
        )
    except subprocess.TimeoutExpired:
        raise ReleaseError(WRANGLER_TIMEOUT_MESSAGE) from None
    except OSError:
        raise ReleaseError(WRANGLER_START_MESSAGE) from None
    if proc.returncode != 0:
        raise ReleaseError(WRANGLER_START_MESSAGE)
    return proc.stdout or ""


def validate_wrangler_entry(entry: Path, version: str) -> Path:
    entry = Path(entry).resolve()
    package_path = None
    for parent in (entry.parent, entry.parent.parent, entry.parent.parent.parent):
        candidate = parent / "package.json"
        if candidate.is_file():
            package_path = candidate
            break
    if package_path is None:
        raise ReleaseError(WRANGLER_START_MESSAGE)
    try:
        package = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ReleaseError(WRANGLER_START_MESSAGE) from None
    if package.get("name") != "wrangler":
        raise ReleaseError(WRANGLER_START_MESSAGE)
    if package.get("version") != version:
        raise ReleaseError(wrangler_version_message(version))
    if not entry.is_file():
        raise ReleaseError(WRANGLER_START_MESSAGE)
    return entry


def find_wrangler_entry(path_value: str, version: str) -> Path:
    for raw in path_value.split(os.pathsep):
        if not raw:
            continue
        directory = Path(raw)
        candidates = (
            directory / "wrangler" / "package.json",
            directory.parent / "wrangler" / "package.json",
            directory / "node_modules" / "wrangler" / "package.json",
        )
        for package_path in candidates:
            if not package_path.is_file():
                continue
            try:
                package = json.loads(package_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if package.get("name") != "wrangler":
                continue
            if package.get("version") != version:
                raise ReleaseError(wrangler_version_message(version))
            bin_field = package.get("bin")
            if isinstance(bin_field, str):
                relative = bin_field
            elif isinstance(bin_field, dict) and bin_field.get("wrangler"):
                relative = str(bin_field["wrangler"])
            else:
                relative = "bin/wrangler.js"
            entry = (package_path.parent / relative).resolve()
            if not entry.is_file():
                raise ReleaseError(WRANGLER_START_MESSAGE)
            return entry
    raise ReleaseError(WRANGLER_START_MESSAGE)


def resolve_wrangler_entry(npx: str, version: str, *, cwd: Path | None = None,
                           timeout: int = COMMAND_TIMEOUT) -> Path:
    output = _probe(
        [npx, "--yes", "--package", f"wrangler@{version}", "node", "-p", "process.env.PATH"],
        cwd=cwd, timeout=timeout,
    )
    return find_wrangler_entry(output.strip(), version)


def wrangler_command(node: str, entry: Path, *args: str) -> list[str]:
    return [node, str(entry), *args]


def verify_wrangler(entry: Path, version: str, *, cwd: Path | None = None,
                    timeout: int = COMMAND_TIMEOUT) -> str:
    text = _probe(wrangler_command("node", entry, "--version"), cwd=cwd, timeout=timeout)
    found = re.search(r"(?i)wrangler[^0-9]*([0-9]+\.[0-9]+\.[0-9]+)", text)
    if found is None:
        found = re.search(r"(?<![0-9])([0-9]+\.[0-9]+\.[0-9]+)(?![0-9])", text)
    if found is None or found.group(1) != version:
        raise ReleaseError(wrangler_version_message(version))
    return version


def run_wrangler(argv: list[str], label: str, *, cwd: Path | None = None) -> str:
    try:
        proc = subprocess.run(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=cwd, timeout=COMMAND_TIMEOUT, text=True, encoding="utf-8", errors="replace", check=False,
        )
    except subprocess.TimeoutExpired:
        raise ReleaseError(WRANGLER_TIMEOUT_MESSAGE) from None
    except OSError:
        raise ReleaseError(WRANGLER_START_MESSAGE) from None
    if proc.returncode != 0:
        raise ReleaseError(f"{label}: command failed (exit {proc.returncode})")
    return proc.stdout or ""


class GithubError(ReleaseError):
    """A failed GitHub call: ``transient`` says whether another try could help."""

    def __init__(self, message: str, *, transient: bool, reason: str):
        super().__init__(message)
        self.transient = transient
        self.reason = reason


HTTP_STATUS = re.compile(r"HTTP[/ ]?(?:\d(?:\.\d)?\s+)?(\d{3})")
GIT_STATUS = re.compile(r"returned error:\s*(\d{3})")
AUTH_MARKERS = ("gh auth login", "bad credentials", "authentication failed",
                "could not read username", "permission denied (publickey)",
                "repository not found")
CONNECTION_MARKERS = (
    "connection reset", "connection refused", "connection timed out", "connection closed",
    "i/o timeout", "tls handshake", "unexpected eof", "eof", "no such host", "dial tcp",
    "temporary failure in name resolution", "could not resolve host", "network is unreachable",
    "error connecting to", "failed to connect", "context deadline exceeded", "broken pipe",
    "rpc failed", "timed out", "stream was not closed cleanly",
)


def classify_github_failure(returncode: int, stderr: str | None) -> tuple[bool, str]:
    """(worth another try, short reason). Only the reason is ever printed."""
    text = stderr or ""
    lowered = text.lower()
    found = HTTP_STATUS.search(text) or GIT_STATUS.search(text)
    if found:
        status = int(found.group(1))
        if status == 403:
            if "secondary rate limit" in lowered or "abuse" in lowered:
                return True, "http_403_secondary_rate_limit"
            if "rate limit" in lowered:
                return False, "rate_limit_exhausted"
            return False, "http_403"
        if status in (408, 429) or 500 <= status <= 599:
            return True, f"http_{status}"
        return False, f"http_{status}"
    if returncode == 4 or any(marker in lowered for marker in AUTH_MARKERS):
        return False, "auth"
    if any(marker in lowered for marker in CONNECTION_MARKERS):
        return True, "connection_error"
    return True, f"exit_{returncode}"


@dataclass(frozen=True)
class Plan:
    worker: Worker
    version: str
    sha: str
    evidence: str
    changed: bool


def run(argv, label, *, cwd=None, data=None, github=None, retry=True):
    """Run one command. ``github`` names a GitHub call: its transient failures are tried
    again (``retry``), and a line ``GITHUB_RETRY=<name> attempt=<n> reason=<kind>`` is
    printed per retry. Neither the token nor any response text is ever printed."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            output = subprocess.run(
                argv, input=data, stdin=subprocess.DEVNULL if data is None else None,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, timeout=COMMAND_TIMEOUT,
                text=True, encoding="utf-8", errors="replace", check=False,
            )
        except OSError:
            if github is None:
                raise ReleaseError(f"{label}: command unavailable or timed out") from None
            raise GithubError(f"{label}: command unavailable", transient=False,
                              reason="command_unavailable") from None
        except subprocess.TimeoutExpired:
            if github is None:
                raise ReleaseError(f"{label}: command unavailable or timed out") from None
            transient, reason, exit_code = True, "timeout", None
        else:
            if output.returncode == 0:
                return output.stdout
            if github is None:
                raise ReleaseError(f"{label}: command failed (exit {output.returncode})")
            transient, reason = classify_github_failure(output.returncode, output.stderr)
            exit_code = output.returncode
        shown = f"exit {exit_code}, {reason}" if exit_code is not None else reason
        if not transient or not retry:
            raise GithubError(f"{label}: command failed ({shown})", transient=transient, reason=reason)
        if attempt == len(RETRY_DELAYS):
            raise GithubError(f"{label}: still failing after {attempt} retries ({reason})",
                              transient=True, reason=reason)
        print(f"GITHUB_RETRY={github} attempt={attempt + 1} reason={reason}", flush=True)
        SLEEP(RETRY_DELAYS[attempt])
    raise AssertionError("unreachable")  # pragma: no cover


def github_call_name(path: str) -> str:
    if path.endswith("/dispatches"):
        return "workflow_dispatch"
    if path == "refs" or path.startswith("refs/"):
        return "git_refs"
    if path.startswith("compare/"):
        return "compare_main"
    if "/attempts/" in path and "/jobs" in path:
        return "run_jobs"
    if path.startswith("workflows/") and "/runs" in path:
        return "workflow_runs"
    if path.startswith("runs/"):
        return "run_status"
    return "actions_api"


def json_object(output, label):
    try:
        value = json.loads(output)
    except ValueError:
        raise ReleaseError(f"{label}: invalid JSON response") from None
    if not isinstance(value, dict):
        raise ReleaseError(f"{label}: expected a JSON object")
    return value


def _commit_present(repo: Path, sha: str) -> bool:
    try:
        output = subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=repo, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=COMMAND_TIMEOUT, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return output.returncode == 0


def _fetch_missing_commits(repo: Path, worker: Worker, deployed: str, target: str) -> None:
    """#9590: a shallow/partial deploy copy may lack the target or baseline
    commit. Fetch each missing one explicitly (``git fetch origin <sha>``)
    before the ancestry verdict; a commit still absent afterwards fails with
    its role named. The verdict itself is never loosened."""
    missing = []
    for role, sha in (("target", target), ("baseline", deployed)):
        if _commit_present(repo, sha):
            continue
        try:
            run(["git", "fetch", "--no-tags", "origin", sha],
                f"{worker.name}: fetch {role} commit {sha}", cwd=repo)
        except ReleaseError:
            # A failed fetch (no origin, unreachable, unknown SHA) leaves the
            # commit missing; the role-named failure below reports it instead
            # of the raw fetch exit.
            pass
        if _commit_present(repo, sha):
            continue
        missing.append(role)
    if missing:
        roles = "+".join(missing)
        shas = " ".join(sha for role, sha in (("target", target), ("baseline", deployed)) if role in missing)
        raise ReleaseError(
            f"{worker.name}: commit missing after fetch ({roles}: {shas})"
        )


def changed_paths(repo: Path, worker: Worker, deployed: str, target: str) -> list[str]:
    _fetch_missing_commits(repo, worker, deployed, target)
    run(["git", "merge-base", "--is-ancestor", deployed, target],
        f"{worker.name}: baseline {deployed} is not an ancestor of target {target}", cwd=repo)
    diff = run(["git", "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-only", "-z",
                deployed, target, "--", *worker.paths],
               f"{worker.name}: compare release inputs", cwd=repo)
    return diff.rstrip("\0").split("\0") if diff else []


def annotated_sha(worker: Worker, annotations: dict) -> tuple[str, str] | None:
    if not isinstance(annotations, dict):
        raise ReleaseError(f"{worker.name}: invalid version annotations")
    tag = annotations.get("workers/tag")
    message = annotations.get("workers/message")
    tagged = tag[4:] if isinstance(tag, str) and tag.startswith("git-") else None
    messaged = (message[len(worker.message_prefix):]
                if isinstance(message, str) and message.startswith(worker.message_prefix) else None)
    if tagged is not None and not SHA_RE.fullmatch(tagged):
        raise ReleaseError(f"{worker.name}: malformed Git version tag")
    if messaged is not None and not SHA_RE.fullmatch(messaged):
        raise ReleaseError(f"{worker.name}: malformed Git version message")
    if tagged and messaged and tagged != messaged:
        raise ReleaseError(f"{worker.name}: conflicting Git version annotations")
    if tagged:
        return tagged, "version-tag"
    if messaged:
        return messaged, "version-message"
    return None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def served_asset_stamp() -> str:
    """Read the ?v=<sha8> stamp of the currently served screen assets."""
    request = Request(SERVED_ASSET_STAMP_URL, headers={
        "User-Agent": "PADIEM-chat-worker-release/1.0", "Accept": "text/html",
    })
    try:
        with build_opener(_NoRedirect()).open(request, timeout=COMMAND_TIMEOUT) as response:
            if response.status != 200:
                raise ReleaseError(f"served screen asset stamp: http_{response.status}")
            html = response.read(2_000_000).decode("utf-8", "replace")
    except ReleaseError:
        raise
    except (HTTPError, URLError, OSError, ValueError):
        raise ReleaseError("served screen asset stamp unavailable") from None
    stamps = local_stamps(html)
    if len(stamps) != 1:
        raise ReleaseError("served screen asset stamp missing or ambiguous")
    stamp = next(iter(stamps))
    if not ASSET_STAMP_RE.fullmatch(stamp):
        raise ReleaseError("served screen asset stamp malformed")
    return stamp


def parse_set_vars(items: list[str]) -> dict[str, str]:
    """Parse --set-var NAME=VALUE pairs. Values are never printed."""
    values: dict[str, str] = {}
    for item in items:
        name, separator, value = item.partition("=")
        if not separator or not VARIABLE_NAME_RE.fullmatch(name):
            raise ReleaseError("--set-var must be NAME=VALUE with an uppercase variable name")
        if name in values:
            raise ReleaseError(f"--set-var names a variable twice: {name}")
        values[name] = value
    return values


class Release:
    def __init__(self, repo: Path, npx: str, cloudflare_cwd: Path, target: str, *,
                 active_sha: str | None = None, set_vars: dict[str, str] | None = None,
                 wrangler_entry: Path | None = None):
        self.repo = repo
        self.wrangler_version = pinned_wrangler_version()
        if wrangler_entry is not None:
            entry = validate_wrangler_entry(Path(wrangler_entry), self.wrangler_version)
            self.wrangler = wrangler_command("node", entry)
        else:
            self.wrangler = None
        self.cloudflare_cwd = cloudflare_cwd
        self.target = target
        self.active_sha = active_sha
        self.set_vars = set_vars
        self._pin_branch: str | None = None

    def cloudflare(self, worker: Worker, *args: str) -> dict:
        label = f"{worker.name}: Wrangler {' '.join(args[:2])}"
        if self.wrangler is None:
            raise ReleaseError(WRANGLER_START_MESSAGE)
        output = run_wrangler([*self.wrangler, *args, "--name", worker.name, "--json"],
                              label, cwd=self.cloudflare_cwd)
        return json_object(output, label)

    def active_version(self, worker: Worker) -> str:
        current = self.cloudflare(worker, "deployments", "status")
        try:
            return resolve_served_version_id({"success": True, "result": {"deployments": [current]}})
        except ServedVersionResolutionError:
            raise ReleaseError(f"{worker.name}: expected one active version at 100% traffic") from None

    def github(self, path: str, *, payload: dict | None = None, root: str = "actions",
               method: str | None = None) -> str:
        # A read is tried again on a transient failure. A write is sent exactly once
        # here: re-sending it could start the workflow twice, so the caller decides.
        args = [*GH, "api", "-H", "X-GitHub-Api-Version: 2026-03-10"]
        if method is not None:
            args += ["--method", method]
            if payload is not None:
                args += ["--input", "-"]
        elif payload is not None:
            args += ["--method", "POST", "--input", "-"]
        location = f"repos/{REPO}/{root}/{path}" if root else f"repos/{REPO}/{path}"
        return run([*args, location], "GitHub Actions API",
                   data=json.dumps(payload) if payload is not None else None,
                   github=github_call_name(path),
                   retry=payload is None and method != "DELETE")

    def production_job(self, stage: Stage, run_id: int, attempt: int) -> dict | None:
        jobs = json_object(self.github(f"runs/{run_id}/attempts/{attempt}/jobs"), "workflow jobs")
        return next((job for job in jobs.get("jobs", []) if job.get("name") == stage.job), None)

    def job_log(self, run_id: int, attempt: int, job_id: int) -> str:
        return run([*GH, "run", "view", str(run_id), "--repo", REPO, "--attempt", str(attempt),
                    "--job", str(job_id), "--log"], "historical B62 deploy log", github="run_log")

    def legacy_edge_sha(self, version: str, metadata: dict) -> tuple[str, str] | None:
        # B62 uploads predating the version tag can be linked through their
        # successful staged-promotion log. The date only narrows the API query.
        if not isinstance(metadata, dict):
            return None
        try:
            day = date.fromisoformat(metadata.get("created_on", "")[:10])
        except (TypeError, ValueError):
            return None
        start, end = day - timedelta(days=1), day + timedelta(days=1)
        path = (f"workflows/{EDGE_STAGE.workflow}/runs?event=workflow_dispatch&branch=main"
                f"&status=success&created={start}..{end}&per_page=100")
        runs = json_object(self.github(path), "historical B62 runs")
        matches = []
        for candidate in runs.get("workflow_runs", []):
            sha = candidate.get("head_sha", "")
            run_id, attempt = candidate.get("id"), candidate.get("run_attempt")
            if (not isinstance(sha, str) or not SHA_RE.fullmatch(sha)
                    or candidate.get("event") != "workflow_dispatch"
                    or candidate.get("head_branch") != "main" or candidate.get("conclusion") != "success"
                    or type(run_id) is not int or type(attempt) is not int):
                continue
            job = self.production_job(EDGE_STAGE, run_id, attempt)
            if not job or job.get("conclusion") != "success" or type(job.get("id")) is not int:
                continue
            log = self.job_log(run_id, attempt, job["id"])
            # gh prefixes each line with the job and step names. Accept only
            # complete timestamped result lines, without logging the source.
            output = (line.rsplit("\t", 1)[-1] for line in log.splitlines())
            verdicts = {line.partition(" ")[2].strip() for line in output
                        if re.match(r"^\d{4}-\d{2}-\d{2}T\S+ ", line)}
            if {f"STAGED_VERSION_ID={version}", "STAGED_PROMOTED=YES",
                    f"DEPLOYED_VERSION_ID={version}"} <= verdicts:
                matches.append((sha, f"workflow-run-{run_id}"))
        if matches and len({sha for sha, _ in matches}) == 1:
            return matches[0]
        return None

    def read_version(self, worker: Worker, version: str) -> dict:
        try:
            data = self.cloudflare(worker, "versions", "view", version)
        except ReleaseError:
            # A transient failure of this one read must not spend another run
            # of the same SHA; only this read is tried once more.
            print("WORKER_VERSIONS_VIEW_RETRY=1", flush=True)
            SLEEP(VERSIONS_VIEW_RETRY_DELAY)
            data = self.cloudflare(worker, "versions", "view", version)
        if data.get("id") != version:
            raise ReleaseError(f"{worker.name}: version metadata ID does not match active deployment")
        return data

    def _operator_active_sha(self, worker: Worker,
                            baseline: tuple[str, str] | None) -> tuple[str, str] | None:
        """Explicit operator SHA for an untagged Chat edge version.

        Fail-closed stays the default: without --active-sha an unannotated
        active version still stops. With it, the supplied commit is recorded
        and accepted only when its 8-character prefix equals the served screen
        asset stamp.
        """
        if not self.active_sha or worker != EDGE:
            return baseline
        if baseline is not None:
            if baseline[0] != self.active_sha:
                raise ReleaseError(
                    f"{worker.name}: operator-supplied active SHA disagrees with the verified commit")
            return baseline
        stamp = served_asset_stamp()
        if self.active_sha[:8] != stamp:
            raise ReleaseError(
                f"{worker.name}: operator-supplied active SHA does not match the served screen asset stamp")
        print(f"WORKER_ACTIVE_SHA_OVERRIDE={worker.name} sha={self.active_sha}"
              f" served_asset_stamp={stamp} evidence=operator-supplied", flush=True)
        return self.active_sha, "operator-supplied"

    def plan(self, worker: Worker) -> Plan:
        version = self.active_version(worker)
        data = self.read_version(worker, version)
        baseline = annotated_sha(worker, data.get("annotations") or {})
        if not baseline and worker == EDGE:
            baseline = self.legacy_edge_sha(version, data.get("metadata") or {})
        baseline = self._operator_active_sha(worker, baseline)
        if not baseline:
            raise ReleaseError(f"{worker.name}: active version {version} has no verified Git commit")
        sha, evidence = baseline
        changes = changed_paths(self.repo, worker, sha, self.target)
        return Plan(worker, version, sha, evidence, bool(changes))

    def _ensure_pin_branch(self) -> str:
        """Point a throwaway release-pin/<short sha> ref at the target and return it.

        The target must be main itself or an ancestor of the current main tip
        (proven through the compare API's merge base, the same read the
        main-currency guard makes): a merge that lands during the deploy no
        longer moves the dispatch ref out from under the run, while a SHA
        that is not on main history is still refused before anything posts.
        """
        if self._pin_branch:
            return self._pin_branch
        main = run(["git", "ls-remote", "--exit-code", "origin", "refs/heads/main"],
                   "refresh GitHub main before dispatch", cwd=self.repo, github="git_ls_remote")
        parts = main.split()
        if len(parts) != 2 or parts[1] != "refs/heads/main" or not SHA_RE.fullmatch(parts[0]):
            raise ReleaseError("main ref could not be read before dispatch")
        main_sha = parts[0]
        if main_sha != self.target:
            comparison = json_object(
                self.github(f"compare/{main_sha}...{self.target}", root=""),
                "main ancestry compare")
            anchor = comparison.get("merge_base_commit")
            base = anchor.get("sha") if isinstance(anchor, dict) else None
            if base != self.target:
                raise ReleaseError("target SHA is not part of main history; rerun with a main SHA")
        pin = f"release-pin/{self.target[:12]}"
        existing: str | None = None
        try:
            created = json_object(
                self.github("refs", payload={"ref": f"refs/heads/{pin}", "sha": self.target},
                            root="git"),
                "pin branch creation")
            obj = created.get("object")
            existing = obj.get("sha") if isinstance(obj, dict) else None
        except GithubError as error:
            if error.reason != "http_422":
                raise
            ref = json_object(self.github(f"refs/heads/{pin}", root="git"), "pin branch read")
            obj = ref.get("object")
            existing = obj.get("sha") if isinstance(obj, dict) else None
        if existing != self.target:
            raise ReleaseError(f"pin branch {pin} already exists at a different SHA")
        self._pin_branch = pin
        print(f"WORKER_PIN={pin} sha={self.target}", flush=True)
        return pin

    def _delete_pin_branch(self) -> str | None:
        """Delete the pin branch; return an error line instead of raising."""
        pin = self._pin_branch
        if not pin:
            return None
        self._pin_branch = None
        try:
            self.github(f"refs/heads/{pin}", root="git", method="DELETE")
        except GithubError as error:
            return f"delete pin branch {pin} failed ({error.reason})"
        print(f"WORKER_PIN_DELETED={pin}", flush=True)
        return None

    def started_run(self, stage: Stage, since: float) -> int | None:
        """The run this dispatch already started, if any. A run takes a moment to
        show up in the listing, so look again on the visibility cadence until
        RUN_LOOKUP_TIMEOUT_SECONDS has passed; a listing 404 inside that bound
        means "not yet visible" and is retried, while every other error stops
        at once, and a listing that stays 404 past the bound fails with it.
        Several candidates are never guessed between."""
        pin = self._pin_branch
        if not pin:
            raise ReleaseError("no pin branch recorded for this dispatch")
        path = (f"workflows/{stage.workflow}/runs?event=workflow_dispatch&branch={pin}"
                f"&head_sha={self.target}&per_page=30")
        attempts = 1 + max(0, (RUN_LOOKUP_TIMEOUT_SECONDS - SETTLE_SECONDS)
                           // RUN_LOOKUP_INTERVAL_SECONDS)
        last_not_visible: GithubError | None = None
        for attempt in range(attempts):
            SLEEP(SETTLE_SECONDS if attempt == 0 else RUN_LOOKUP_INTERVAL_SECONDS)
            try:
                listing = json_object(self.github(path), "started workflow runs")
            except GithubError as error:
                if error.reason != "http_404":
                    raise
                last_not_visible = error
                continue
            last_not_visible = None
            found = []
            for candidate in listing.get("workflow_runs", []):
                try:
                    created = datetime.fromisoformat(
                        str(candidate.get("created_at", "")).replace("Z", "+00:00")).timestamp()
                except ValueError:
                    continue
                if (type(candidate.get("id")) is int and candidate.get("head_sha") == self.target
                        and candidate.get("head_branch") == pin
                        and candidate.get("event") == "workflow_dispatch"
                        and candidate.get("path") == f".github/workflows/{stage.workflow}"
                        and created >= since):
                    found.append(candidate["id"])
            if len(found) > 1:
                raise ReleaseError("several runs started for this dispatch; inspect Actions before retrying")
            if found:
                return found[0]
        if last_not_visible is not None:
            raise last_not_visible
        return None

    def dispatch(self, stage: Stage, extra_inputs: dict[str, str] | None = None) -> int:
        pin = self._ensure_pin_branch()
        inputs = {"mode": stage.mode, "target_sha": self.target,
                  "confirmation": stage.confirmation}
        if extra_inputs:
            inputs.update(extra_inputs)
        payload = {"ref": pin, "inputs": inputs}
        path = f"workflows/{stage.workflow}/dispatches"
        since = datetime.now(timezone.utc).timestamp() - STARTED_WINDOW
        for attempt in range(len(RETRY_DELAYS) + 1):
            accepted = False
            try:
                output = self.github(path, payload=payload)
            except GithubError as error:
                if not error.transient:
                    raise
                reason = error.reason
            else:
                try:
                    run_id = json_object(output, "workflow dispatch receipt").get("workflow_run_id")
                except ReleaseError:
                    run_id = None
                if type(run_id) is int and run_id > 0:
                    return run_id
                accepted, reason = True, "receipt_unreadable"
            # The request may have been accepted even though the answer was lost. Look
            # for the run it started BEFORE anything is sent again.
            started = self.started_run(stage, since)
            if started is not None:
                print(f"GITHUB_RESUME=workflow_dispatch run={started}", flush=True)
                return started
            if accepted:
                raise ReleaseError("dispatch returned no run ID; inspect Actions before retrying")
            if attempt == len(RETRY_DELAYS):
                raise ReleaseError(f"workflow dispatch still failing after {attempt} retries ({reason})")
            print(f"GITHUB_RETRY=workflow_dispatch attempt={attempt + 1} reason={reason}", flush=True)
            SLEEP(RETRY_DELAYS[attempt])
        raise AssertionError("unreachable")  # pragma: no cover

    def wait(self, stage: Stage, run_id: int) -> None:
        pin = self._pin_branch
        if not pin:
            raise ReleaseError("workflow run has no recorded pin branch")
        deadline = time.monotonic() + WORKFLOW_WAIT
        next_update = 0.0
        detail_not_visible = 0
        while time.monotonic() < deadline:
            try:
                result = json_object(self.github(f"runs/{run_id}"), "workflow run")
            except GithubError as error:
                # Same visibility lag as the listing lookup: a 404 here right
                # after dispatch means "not yet readable", so keep looking on
                # the lookup cadence until the bound passes -- then fail with
                # that same 404. Every other error still stops at once.
                if error.reason != "http_404":
                    raise
                detail_not_visible += 1
                if detail_not_visible > RUN_LOOKUP_TIMEOUT_SECONDS // RUN_LOOKUP_INTERVAL_SECONDS:
                    raise
                SLEEP(RUN_LOOKUP_INTERVAL_SECONDS)
                continue
            detail_not_visible = 0
            if (result.get("head_sha") != self.target or result.get("head_branch") != pin
                    or result.get("event") != "workflow_dispatch"
                    or result.get("path") != f".github/workflows/{stage.workflow}"):
                raise ReleaseError(f"run {run_id}: workflow or release SHA mismatch")
            if result.get("status") == "completed":
                attempt = result.get("run_attempt")
                if result.get("conclusion") != "success" or type(attempt) is not int:
                    raise ReleaseError(f"run {run_id}: workflow did not succeed")
                job = self.production_job(stage, run_id, attempt)
                if not job or job.get("conclusion") != "success":
                    raise ReleaseError(f"run {run_id}: production job did not succeed")
                return
            if time.monotonic() >= next_update:
                print(f"WORKER_WAIT=run-{run_id} awaiting completion", flush=True)
                next_update = time.monotonic() + 60
            time.sleep(10)
        raise ReleaseError(f"run {run_id}: wait timed out; inspect its conclusion before retrying")

    def verify(self, worker: Worker, previous: str) -> None:
        # A successful run must leave a newly active, SHA-tagged version.
        for attempt in range(6):
            version = self.active_version(worker)
            if version != previous:
                data = self.read_version(worker, version)
                source = annotated_sha(worker, data.get("annotations") or {})
                if source and source[0] == self.target:
                    print(f"WORKER_VERIFIED={worker.name} version={version} sha={self.target}", flush=True)
                    return
                raise ReleaseError(f"{worker.name}: active version does not identify the release SHA")
            if attempt < 5:
                time.sleep(5)
        raise ReleaseError(f"{worker.name}: active version did not advance after the workflow")

    def _execute_config_only(self, *, apply: bool) -> None:
        """Official switch-only path: keep the served code commit, change plain vars.

        The same B62 deploy workflow uploads the version with --tag git-<sha>
        and the standard message, so the next release's commit check passes.
        Values are sent in the private dispatch payload and never printed.
        """
        plan = self.plan(EDGE)
        print(f"WORKER_PLAN_TARGET={self.target}", flush=True)
        print(f"WORKER_PLAN={EDGE.name} CONFIG_ONLY sha={plan.sha} version={plan.version}"
              f" via={plan.evidence}", flush=True)
        if plan.sha != self.target:
            raise ReleaseError(
                f"{EDGE.name}: config-only cannot change the code commit; the served code is {plan.sha}")
        print(f"WORKER_CONFIG_ONLY={EDGE.name} vars={','.join(sorted(self.set_vars or {}))}", flush=True)
        if not apply:
            print(f"WORKER_WORKFLOW={EDGE_STAGE.workflow} WOULD_DISPATCH mode={EDGE_STAGE.mode}"
                  f" target_sha={self.target}", flush=True)
            return
        failure: BaseException | None = None
        try:
            if self.active_version(EDGE) != plan.version:
                raise ReleaseError(f"{EDGE.name}: active version changed while planning; rerun preflight")
            print(f"WORKER_PREVIOUS_VERSION={EDGE.name} {plan.version}", flush=True)
            print(f"WORKER_DISPATCH={EDGE_STAGE.workflow} mode={EDGE_STAGE.mode}"
                  f" target_sha={self.target}", flush=True)
            set_var = json.dumps(self.set_vars or {}, separators=(",", ":"))
            run_id = self.dispatch(EDGE_STAGE, extra_inputs={"set_var": set_var})
            print(f"WORKER_RUN=https://github.com/{REPO}/actions/runs/{run_id}", flush=True)
            self.wait(EDGE_STAGE, run_id)
            self.verify(EDGE, plan.version)
        except BaseException as exc:
            failure = exc
        delete_error = self._delete_pin_branch()
        if delete_error and failure is None:
            failure = ReleaseError(delete_error)
        if failure is not None:
            raise failure
        print("WORKER_SMOKE_REQUIRED=YES", flush=True)

    def execute(self, *, apply: bool) -> None:
        if self.set_vars is not None:
            self._execute_config_only(apply=apply)
            return
        plan = {worker: self.plan(worker) for stage in STAGES for worker in stage.workers}
        print(f"WORKER_PLAN_TARGET={self.target}", flush=True)
        for stage in STAGES:
            for worker in stage.workers:
                item = plan[worker]
                print(f"WORKER_PLAN={worker.name} {'CHANGED' if item.changed else 'UNCHANGED'}"
                      f" sha={item.sha} version={item.version} via={item.evidence}", flush=True)

        failure: BaseException | None = None
        try:
            self._run_stages(plan, apply)
        except BaseException as exc:
            failure = exc
        delete_error = self._delete_pin_branch()
        if delete_error and failure is None:
            failure = ReleaseError(delete_error)
        if failure is not None:
            raise failure
        # A retry of the same SHA must repeat a smoke that may have failed
        # after the workflows already succeeded.
        smoke_required = any(item.changed or item.sha == self.target for item in plan.values())
        print(f"WORKER_SMOKE_REQUIRED={'YES' if smoke_required else 'NO'}", flush=True)

    def _run_stages(self, plan, apply: bool) -> None:
        for stage in STAGES:
            if not any(plan[worker].changed for worker in stage.workers):
                print(f"WORKER_WORKFLOW={stage.workflow} SKIP", flush=True)
                continue
            if not apply:
                print(f"WORKER_WORKFLOW={stage.workflow} WOULD_DISPATCH mode={stage.mode}"
                      f" target_sha={self.target}", flush=True)
                continue
            for worker in stage.workers:
                if self.active_version(worker) != plan[worker].version:
                    raise ReleaseError(f"{worker.name}: active version changed while planning; rerun preflight")
                print(f"WORKER_PREVIOUS_VERSION={worker.name} {plan[worker].version}", flush=True)
            print(f"WORKER_DISPATCH={stage.workflow} mode={stage.mode} target_sha={self.target}", flush=True)
            run_id = self.dispatch(stage)
            print(f"WORKER_RUN=https://github.com/{REPO}/actions/runs/{run_id}", flush=True)
            self.wait(stage, run_id)
            for worker in stage.workers:
                self.verify(worker, plan[worker].version)


def has_cloudflare_credentials() -> bool:
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return bool(os.environ.get("CLOUDFLARE_API_TOKEN") or any(
        (root / ".wrangler/config/default.toml").is_file() for root in (home, config)
    ))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--target-sha", required=True)
    parser.add_argument("--npx", required=True)
    parser.add_argument("--wrangler-entry", type=Path, default=None,
                        help="Resolved pinned wrangler.js path, shared from the release script")
    parser.add_argument("--apply", action="store_true", help="Run official production workflows")
    parser.add_argument("--config-only", action="store_true",
                        help="Change only plain Worker variables; keep the served code commit and its git-<sha> tag")
    parser.add_argument("--set-var", action="append", default=[], metavar="NAME=VALUE",
                        help="With --config-only: variable override (name is logged, value never is)")
    parser.add_argument("--active-sha", default="",
                        help="Explicit Git commit for an untagged active Chat edge version; must match the served screen asset stamp")
    args = parser.parse_args()
    if not SHA_RE.fullmatch(args.target_sha):
        parser.error("target SHA must be the full Git commit")
    if args.active_sha and not SHA_RE.fullmatch(args.active_sha):
        parser.error("--active-sha must be the full Git commit")
    if args.config_only != bool(args.set_var):
        parser.error("--config-only and --set-var must be used together")
    try:
        set_vars = parse_set_vars(args.set_var) if args.config_only else None
    except ReleaseError as error:
        parser.error(str(error))
    try:
        if not os.environ.get("CLOUDFLARE_ACCOUNT_ID") or not has_cloudflare_credentials():
            raise ReleaseError("Cloudflare account configuration or read credentials unavailable")
        os.environ.update({"GH_PROMPT_DISABLED": "1", "WRANGLER_SEND_METRICS": "false", "NO_COLOR": "1"})
        version = pinned_wrangler_version()
        # An empty cwd keeps Wrangler from loading a checkout's .env or config.
        with tempfile.TemporaryDirectory(prefix="chat-worker-read-") as directory:
            if args.wrangler_entry is not None:
                entry = validate_wrangler_entry(args.wrangler_entry, version)
            else:
                entry = resolve_wrangler_entry(args.npx, version, cwd=Path(directory))
            verify_wrangler(entry, version, cwd=Path(directory))
            Release(args.repo.resolve(), args.npx, Path(directory), args.target_sha,
                    active_sha=args.active_sha or None, set_vars=set_vars,
                    wrangler_entry=entry).execute(apply=args.apply)
    except ReleaseError as error:
        print(f"WORKER_RELEASE={'FAILED' if args.apply else 'UNRESOLVED'} {error}", flush=True)
        if args.apply:
            print("WORKER_RECOVERY=Inspect the exact run and previous versions. See the release README for recovery.",
                  flush=True)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
