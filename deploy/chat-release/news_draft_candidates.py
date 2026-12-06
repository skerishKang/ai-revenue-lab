#!/usr/bin/env python3
"""배포 사이에 머지된 PR을 모아 '새 소식' 초안 후보 파일을 만든다. 게시하지 않는다.

`release_chat.ps1` 이 성공한 배포 끝에서 부르는 도구다(#7847 4번). 이 파일은
사용자가 느낄 변화의 후보 목록만 남기고, 문구·출처·게시는 사람이 정한다
(`deploy/chat-release/README.md`).

동작:

1. 직전 배포 SHA 를 정한다. `--prev-sha` 가 있으면 그것을, 없으면 마지막으로
   성공한 배포 감사 로그(`release_<n>.log`)의 `SHA=` 줄을 읽는다. 둘 다 없거나
   이번 배포의 조상이 아니면 "범위 확인 못 함" 으로 적고 PR 목록을 비운다
   (최근 N개로 대신하지 않는다).
2. `git log --first-parent <직전>..<이번>` 에서 머지 커밋 메시지의 PR 번호를
   모은다. squash 머지의 `제목 (#1234)` 과 `Merge pull request #1234 from ...`
   둘 다 읽고, PR 제목은 커밋 메시지에서 가져온다. 네트워크 호출은 없다.
3. 바뀐 파일 경로로 화면·인증 화면·PC 연결 프로그램·서버만·도구만을 나눈다.
   뒤의 둘은 "제외 후보" 로 표시한다. 커밋 메시지가 "이 기능은 기본이 꺼짐"
   이라고 말하면 "꺼진 기능 — 제외 후보" 를 붙인다(스위치가 꺼진 상태를 고친
   PR 은 해당하지 않는다).
4. `deploy/chat-release/news_drafts/<날짜>-<sha8>.md` 에 범위, 분류별 PR 목록,
   게시 전 사람이 고칠 것, dry-run 명령 틀(제목·설명 비움)을 쓴다.

성공하면 마지막 줄에 `draft=<절대 경로>` 를, 실패하면
`news_draft=skipped reason=<코드>` 한 줄을 출력한다. 실패해도 배포 결과는
바뀌지 않는다(호출하는 배포 스크립트가 경고 한 줄만 남긴다).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

#: 같은 이름의 파일이 있으면 덮어쓰지 않고 번호를 붙인다. 한 배포는 한 파일이다.
DEFAULT_OUT_DIR = Path("deploy/chat-release/news_drafts")

SQUASH_PR = re.compile(r'^(?P<title>.+?)\s+\(#(?P<number>\d+)\)\s*$')
MERGE_PR = re.compile(r'^Merge pull request #(?P<number>\d+) from \S+')
SHA_FULL = re.compile(r'^[0-9a-f]{40}$')
LOG_NAME = re.compile(r'^release_(\d+)\.log$')
LOG_SHA = re.compile(r'^\s*SHA=([0-9a-f]{40})\s*$', re.M)
LOG_FAILURE = re.compile(r'STEP\d+b?_FAIL|PAGES_VERIFY_FAIL|FRONT_ROLLED_BACK_TO|RELEASE_ABORT=')

# ── 경로 분류 규칙 ────────────────────────────────────────────────────────────
# 앞에서부터 먼저 맞는 규칙 하나를 쓴다: 도구만 → 화면 → 인증 화면 → PC → 서버.
# 화면은 사용자가 Chat 에서 보는 정적·React 파일이다. 관리자 화면(static/admin*)도
# 경로상 화면으로 들어오므로, 게시 전 확인 목록에서 사람이 걸러 낸다.
TOOLING_PREFIXES = (
    ".github/", "deploy/", "docs/", "ops/", "scripts/", "tests/", "tools/",
)
TOOLING_SEGMENTS = ("/tests/", "/test/", "/docs/", "/tools/")
#: 의존성 잠금·시험 도구 목록은 화면이 아니라 빌드 입력이라 제외 후보로 둔다.
TOOLING_SUFFIXES = (".md", "pylock.toml", "package-lock.json", "pnpm-lock.yaml", "uv.lock")
TOOLING_NAMES = re.compile(
    r'^(?:requirements[^/]*\.txt|pyproject\.toml|setup\.cfg|package\.json|[^/]*\.lock)$')
SCREEN_PREFIXES = (
    "apps/padiem-chat/static/",
    "apps/padiem-chat-front/static/",
    "apps/padiem-chat-react/src/",
    "apps/padiem-chat-pages/",
)
AUTH_SCREEN_PREFIX = "apps/padiem-auth/"
AUTH_SCREEN_SUFFIXES = (".html", ".css", ".js", ".mjs")
#: 인증 Worker 자체는 화면이 아니라 서버다.
AUTH_SERVER_FILES = ("apps/padiem-auth/worker.mjs", "apps/padiem-auth/wrangler.toml")
PC_PREFIXES = (
    "apps/claw-connect/",
    "apps/korean-ai-code-agent/",
    "apps/padiem-desktop-shell/",
    "apps/padiem-android-connector/",
)

GROUP_TITLES = {
    "screen": "화면 (static·React)",
    "auth-screen": "인증 화면",
    "pc-connector": "PC 연결 프로그램",
    "server-only": "서버만",
    "tooling-only": "시험·문서·CI·배포 도구만",
}
EXCLUDED_GROUPS = ("server-only", "tooling-only")
GROUP_BY_CLASS = (
    ("screen", "screen"),
    ("auth-screen", "auth-screen"),
    ("pc-connector", "pc-connector"),
    ("server-only", "server"),
)

#: "이 기능은 기본이 꺼진 채 나간다" 는 표시. 스위치가 꺼진 상태의 동작을 고친
#: PR(#9498 같은 것)은 여기에 걸리지 않도록 "기본 꺼짐" 과 영어 default off 만 본다.
OFF_SUBJECT = re.compile(r'스위치\s*꺼짐|기본\s*꺼짐|기본값?\s*(?:은|이)?\s*off|default\s+off', re.I)
OFF_BODY = re.compile(r'기본\s*꺼짐|defaults?\s+(?:to\s+)?off|ships?\s+off|feature[- ]flag[^\n]{0,30}\boff\b', re.I)


class GitError(RuntimeError):
    """로컬 git 호출이 실패했다. 부분 결과로 초안을 쓰지 않는다."""


def _git(repo: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    except OSError as exc:
        raise GitError(f"git not runnable: {exc}") from exc
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {proc.stderr.strip().splitlines()[-1:]}")
    return proc.stdout


def resolve_commit(repo: Path, ref: str) -> str:
    out = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
    if not SHA_FULL.match(out):
        raise GitError(f"not a commit: {ref}")
    return out


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", older, newer],
        capture_output=True, text=True,
    )
    return proc.returncode == 0


def _log_candidates(log_dir: Path, current_log: Path | None) -> list[Path]:
    """성공한 실제 배포 로그만, 최신 번호부터. dry-run·실패 로그는 배포가 아니다."""
    if not log_dir.is_dir():
        return []
    current = current_log.resolve() if current_log else None
    found = []
    for path in log_dir.iterdir():
        match = LOG_NAME.match(path.name)
        if not match or (current and path.resolve() == current):
            continue
        found.append((int(match.group(1)), path))
    found.sort(reverse=True)
    return [path for _, path in found[:50]]


def resolve_prev_sha(repo: Path, sha: str, log_dir: Path, current_log: Path | None) -> tuple[str | None, str]:
    """직전 배포 SHA 와 그 근거 문구. 못 찾으면 (None, 이유)."""
    for path in _log_candidates(log_dir, current_log):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "release complete" not in text or LOG_FAILURE.search(text):
            continue
        shas = LOG_SHA.findall(text)
        if not shas:
            continue
        candidate = shas[-1]
        if candidate == sha or not is_ancestor(repo, candidate, sha):
            continue
        return candidate, f"성공한 배포 감사 로그 `{path.name}` 의 `SHA=` 줄"
    return None, "성공한 배포 감사 로그에서 이번 배포의 조상 SHA 를 찾지 못함"


def _files_of(repo: Path, commit: str) -> list[str]:
    try:
        out = _git(repo, "diff", "--name-only", "--no-renames", f"{commit}^", commit)
    except GitError:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def classify_path(path: str) -> str:
    p = path.replace("\\", "/")
    if (p.startswith(TOOLING_PREFIXES) or p.endswith(TOOLING_SUFFIXES)
            or TOOLING_NAMES.match(p.rsplit("/", 1)[-1])):
        return "tooling"
    if any(segment in "/" + p for segment in TOOLING_SEGMENTS):
        return "tooling"
    if p.startswith(SCREEN_PREFIXES):
        return "screen"
    if (p.startswith(AUTH_SCREEN_PREFIX) and p.endswith(AUTH_SCREEN_SUFFIXES)
            and not p.startswith(AUTH_SERVER_FILES)):
        return "auth-screen"
    if p.startswith(PC_PREFIXES):
        return "pc-connector"
    return "server"


def classify_change(paths: list[str]) -> str:
    classes = {classify_path(path) for path in paths}
    if not classes or classes == {"tooling"}:
        return "tooling-only"
    for key, cls in GROUP_BY_CLASS:
        if cls in classes:
            return key
    return "tooling-only"


def is_disabled_feature(subject: str, body: str) -> bool:
    return bool(OFF_SUBJECT.search(subject) or OFF_BODY.search(body))


def _message_parts(subject: str, body: str) -> tuple[int, str] | None:
    """(PR 번호, PR 제목). PR 번호가 없는 커밋은 새 소식 대상이 아니다."""
    merge = MERGE_PR.match(subject)
    if merge:
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        return int(merge.group("number")), (lines[0] if lines else subject)
    squash = SQUASH_PR.match(subject)
    if squash:
        return int(squash.group("number")), squash.group("title").strip()
    return None


def collect_pull_requests(repo: Path, prev: str, sha: str) -> list[dict]:
    out = _git(repo, "log", "--first-parent", "--format=%H%x1f%s%x1f%b%x1e", f"{prev}..{sha}")
    seen: dict[int, dict] = {}
    for record in out.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        parts = record.split("\x1f")
        if len(parts) < 3:
            continue
        commit, subject, body = parts[0].strip(), parts[1], parts[2]
        parsed = _message_parts(subject, body)
        if not parsed:
            continue
        number, title = parsed
        if number in seen:
            continue
        paths = _files_of(repo, commit)
        seen[number] = {
            "number": number,
            "title": title,
            "commit": commit,
            "group": classify_change(paths),
            "disabled": is_disabled_feature(subject, body),
            "files": paths,
        }
    return list(seen.values())


def _unique_path(out_dir: Path, name: str) -> Path:
    candidate = out_dir / name
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    index = 2
    while True:
        candidate = out_dir / f"{stem}-{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _render(date: str, sha: str, prev: str | None, prev_note: str,
            prs: list[dict]) -> str:
    lines = [
        f"# Chat 새 소식 후보 — {date} (배포 {sha[:8]})",
        "",
        "게시하지 않은 후보 파일입니다. 배포 스크립트가 자동으로 남긴 것이고 문구는 아직",
        "없습니다. `deploy/chat-release/README.md` 의 새 소식 절차대로 사람이 초안을 쓰고",
        "출처를 고른 뒤, dry-run 을 먼저 출력하고 확인한 뒤에만 `--apply` 로 올립니다.",
        "",
        "## 배포 범위",
        "",
        f"- 이번 배포: `{sha}`",
    ]
    if prev:
        lines.append(f"- 직전 배포: `{prev}`")
    else:
        lines.append("- 직전 배포: 확인 못 함 — **범위 확인 못 함**")
    lines.append(f"- 직전 배포 SHA 확인 방법: {prev_note}")
    lines.append("")
    if not prev:
        lines.extend([
            "직전 배포 SHA 를 확인하지 못해 이번 범위의 PR 목록은 비워 두었습니다. 최근",
            "몇 개로 대신하지 않습니다. 배포 담당자에게 직전 배포 SHA 를 받아",
            "`--prev-sha <sha>` 로 다시 실행하세요.",
            "",
        ])
    elif not prs:
        lines.extend([
            "이번 범위에 머지 커밋 메시지에서 PR 번호를 읽은 변경이 없습니다. 서버·도구만",
            "바뀐 배포라면 새 소식이 없을 수 있습니다.",
            "",
        ])

    for group, title in GROUP_TITLES.items():
        lines.append(f"## {title}")
        lines.append("")
        members = [pr for pr in prs if pr["group"] == group]
        if not members:
            lines.append("(없음)")
        for pr in members:
            if pr["disabled"]:
                mark = " — 꺼진 기능 — 제외 후보"
            elif group in EXCLUDED_GROUPS:
                mark = " — 제외 후보"
            else:
                mark = ""
            lines.append(f"- #{pr['number']} {pr['title']}{mark}")
        lines.append("")

    lines.extend([
        "## 게시 전 사람이 고칠 것",
        "",
        "- 위 목록은 파일 경로 규칙으로 나눈 후보입니다. 사용자가 실제로 느끼는 변화만",
        "  1~3개 항목으로 묶으세요.",
        "- `서버만`, `시험·문서·CI·배포 도구만`, `꺼진 기능` 은 기본적으로 빼고, 관리자",
        "  화면만 바뀐 항목도 사용자 소식에서는 빼세요.",
        "- 제목·설명은 쉬운 한국어 1~2문장으로 쓰고, 기술 용어·이슈 번호·파일 이름·사람",
        "  이름은 넣지 마세요.",
        "- 출처(`ai_tester`/`user`/`none`)를 고르고, 사용자 의견으로 고친 항목은 의견",
        "  번호를 연결하세요.",
        "- 문구와 출처를 CTO 가 확인한 뒤 dry-run 을 출력하고, 확인한 뒤에만 `--apply`",
        "  로 올립니다.",
        "",
        "## dry-run 명령 틀 (제목·설명은 비워 둠)",
        "",
        "```bash",
        "sudo -u root /opt/padiem/chat-com2/venv/bin/python \\",
        "  /opt/padiem/com2-deploy/ops/apps/padiem-chat/tools/chat_news_publish.py \\",
        f"  --version {date.replace('-', '.')} --kind improved --source none \\",
        '  --title "" --detail ""',
        "```",
        "",
    ])
    return "\n".join(lines)


def build(repo: Path, sha_ref: str, prev_ref: str | None, log_dir: Path,
          current_log: Path | None, out_dir: Path, date: str | None) -> Path:
    sha = resolve_commit(repo, sha_ref)
    release_date = date or _git(repo, "log", "-1", "--format=%cs", sha).strip()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', release_date):
        raise GitError("release date unreadable")

    if prev_ref:
        prev = resolve_commit(repo, prev_ref)
        if prev == sha or not is_ancestor(repo, prev, sha):
            prev, note = None, f"지정한 직전 배포 SHA(`{prev_ref}`)가 이번 배포의 조상이 아님"
        else:
            note = "`--prev-sha` 로 지정"
    else:
        prev, note = resolve_prev_sha(repo, sha, log_dir, current_log)

    prs = collect_pull_requests(repo, prev, sha) if prev else []
    prs.sort(key=lambda item: item["number"])

    out_dir.mkdir(parents=True, exist_ok=True)
    path = _unique_path(out_dir, f"{release_date}-{sha[:8]}.md")
    path.write_text(_render(release_date, sha, prev, note, prs), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--sha", default="HEAD", help="이번 배포 SHA (기본 HEAD)")
    parser.add_argument("--prev-sha", help="직전 배포 SHA (없으면 배포 감사 로그에서 읽는다)")
    parser.add_argument("--release-log", help="지금 실행 중인 배포 로그 (후보에서 제외)")
    parser.add_argument("--log-dir", help="배포 감사 로그 폴더 (기본 USERPROFILE/HOME)")
    parser.add_argument("--out-dir", help="초안 폴더 (기본 저장소의 deploy/chat-release/news_drafts)")
    parser.add_argument("--date", help="파일 날짜 YYYY-MM-DD (기본 이번 배포 커밋 날짜)")
    args = parser.parse_args(argv)

    repo = Path(args.repo).resolve()
    log_dir = Path(args.log_dir) if args.log_dir else Path(
        os.environ.get("USERPROFILE") or os.environ.get("HOME") or ".")
    current_log = Path(args.release_log) if args.release_log else None
    out_dir = Path(args.out_dir) if args.out_dir else repo / DEFAULT_OUT_DIR
    try:
        path = build(repo, args.sha, args.prev_sha, log_dir, current_log, out_dir, args.date)
    except GitError as exc:
        print(f"news_draft=skipped reason=git_failed detail={exc}")
        return 2
    except OSError:
        print("news_draft=skipped reason=write_failed")
        return 2
    print(f"draft={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
