#!/usr/bin/env python3
"""Read-only: do the trees the services run match the deployed commit? (#9696)

The method of the #9697 investigation. For every service, each file the repository
ships for it at the commit is hashed (sha256 of the bytes `git archive` writes, the
bytes the deploy script mirrored) and compared with the file the service really runs,
reached through the links the service itself uses. A file that differs or is missing
is listed; a file only the running tree has is counted, and listed with --show-extra.

Nothing is written, moved, restarted or fetched: files are opened for reading, git is
asked to archive and resolve a commit, and the output is text on stdout. It is not
scheduled anywhere; run it by hand.

  python3 check_running_trees.py --ops-checkout PATH [--sha SHA] [--services chat,p01,...]
                                 [--show-extra] [--fail-on-extra]

--sha defaults to the commit the operating checkout is on (the deploy script moves it
to the commit it last applied). The service roots are the deploy script's own
settings (PADIEM_COM2_CHAT_ROOT, _P01_APP, _B14_APP, _MESH_QUEUE_APP,
_ORACLE_MESH_ROOT, _GIT) and can be overridden with --root SERVICE=PATH.

Output: one RUNNING_TREE line per service, DIFF/MISSING lines under it, and a last
RUNNING_TREES line. Exit 0 every installed service matches, 1 a file differs or is
missing, 2 the check could not be completed (an unreadable file, an unknown commit).
A service that is not installed on the host is reported NOT_INSTALLED, not as a diff.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tarfile

READ_CHUNK = 1 << 20  # tier-limit-keep: 4 메모리 보호: 파일을 통째로 읽지 않고 나눠서 해시한다
BRIEF_CHARS = 200  # tier-limit-keep: 4 출력 줄 보호: 오류 문구는 한 줄에 들어가게 자른다

CORE = "packages/padiem-ai-core/padiem_ai_core"
CONTROL_PLANE = "packages/padiem-control-plane/padiem_control_plane"
KAGENT = "apps/korean-ai-code-agent/src/kagent"
ENGINE = "apps/padiem-ai-engine"

# service -> where its root comes from, what part of the root is the tree, the
# (path inside the tree, path in the repository) pairs it runs, and how to read it.
# The pairs are the ones the deploy installers create: chat/install.sh links,
# p01/stage_code.sh copies, the b14 and executor links, stage_queue_code's mirror.
SERVICES = {
    "chat": {
        "env": "PADIEM_COM2_CHAT_ROOT", "default": "/opt/padiem/chat-com2", "inside": "",
        "parts": [
            ("app", "apps/padiem-chat/app"), ("padiem_ai_core", CORE),
            ("padiem_control_plane", CONTROL_PLANE),
            ("padiem_auth_verify.py", "packages/padiem-auth-verify/verify.py"),
            ("com2_edge_proof.py", "packages/padiem-control-plane/com2_edge_proof.py"),
            ("kagent", KAGENT),
            ("padiem_ai_engine_client", ENGINE + "/clients/python/padiem_ai_engine_client"),
        ],
    },
    "p01": {
        "env": "PADIEM_COM2_P01_APP", "default": "/opt/padiem/p01", "inside": "app",
        "parts": [(name, ENGINE + "/" + name) for name in
                  ("app", "clients", "ingress", "migrations", "asgi.py", "worker.py", "worker_identity.py")]
        + [("padiem_ai_core", CORE), ("padiem_control_plane", CONTROL_PLANE), ("kagent", KAGENT)],
    },
    "b14": {
        "env": "PADIEM_COM2_B14_APP", "default": "/opt/padiem/b14/app", "inside": "",
        "parts": [("", "apps/korean-ai-platform")],
        # The deploy stages the shared Core and control-plane packages into this tree.
        "staged": ("padiem_ai_core", "padiem_control_plane"),
    },
    "queue": {
        "env": "PADIEM_COM2_MESH_QUEUE_APP", "default": "/opt/padiem/mesh-queue", "inside": "",
        "parts": [("", "apps/padiem-mesh-queue"), ("app", "apps/padiem-chat/app"),
                  ("padiem_ai_core", CORE), ("padiem_control_plane", CONTROL_PLANE)],
        # The root also holds the database, queue.env, backups and the venv: only the
        # repository's own files are compared, and the installer-managed copies are skipped.
        "runtime_root": True, "skip": ("tests/", "deploy/"), "skip_suffix": (".md",),
    },
    "executor": {
        "env": "PADIEM_COM2_ORACLE_MESH_ROOT", "default": "/opt/padiem/oracle-mesh", "inside": "kagent-src",
        "parts": [("kagent", KAGENT), ("padiem_ai_core", CORE)],
    },
}


class Unverifiable(Exception):
    pass


def brief(text: str) -> str:
    return " ".join(text.split())[:BRIEF_CHARS]


def git_run(git: str, checkout: str, *args: str) -> str:
    done = subprocess.run([git, "-C", checkout, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120, check=False)  # tier-limit-keep: 4 git 한 번이 끝나는 조건
    if done.returncode != 0:
        raise Unverifiable("git %s failed: %s" % (args[0], brief(done.stderr)))
    return done.stdout.strip()


def digest_stream(handle) -> str:
    sha = hashlib.sha256()
    while True:
        block = handle.read(READ_CHUNK)
        if not block:
            return sha.hexdigest()
        sha.update(block)


def repo_hashes(git: str, checkout: str, commit: str, paths: list) -> dict:
    """{repository path: sha256} of every file the commit has under the given paths."""
    present = git_run(git, checkout, "ls-tree", "--name-only", commit, "--", *paths).splitlines()
    hashes: dict = {}
    if not present:
        return hashes
    proc = subprocess.Popen([git, "-C", checkout, "archive", "--format=tar", commit, "--", *present],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
            for member in archive:
                if member.isfile():
                    hashes[member.name] = digest_stream(archive.extractfile(member))
    finally:
        proc.stdout.close()
        error = proc.stderr.read().decode("utf-8", "replace").strip()
        if proc.wait() != 0:
            raise Unverifiable("git archive failed: " + brief(error))
    return hashes


def running_files(path: str) -> dict:
    """{path inside the part: real file} for what a service runs at path (links resolved once)."""
    real = os.path.realpath(path)
    if os.path.isfile(real):
        return {"": real}
    found = {}
    for here, dirs, names in os.walk(real, followlinks=False):
        dirs[:] = [name for name in dirs if name != "__pycache__"]
        for name in names:
            if not name.endswith(".pyc"):
                full = os.path.join(here, name)
                found[os.path.relpath(full, real).replace(os.sep, "/")] = full
    return found


def skipped(service: dict, inner: str) -> bool:
    return inner.startswith(tuple(service.get("skip", ()))) or inner.endswith(tuple(service.get("skip_suffix", ())))


def check_service(name: str, service: dict, root: str, repo: dict, show_extra: bool, out) -> dict:
    """Compare one service. out collects lines; the result counts what was found."""
    tree = os.path.join(root, service["inside"]) if service["inside"] else root
    result = {"state": "NOT_INSTALLED", "files": 0, "differ": 0, "missing": 0, "extra": 0, "unreadable": 0}
    if not os.path.lexists(tree):
        return result
    lines = []
    for inner_path, repo_path in service["parts"]:
        expected = {key[len(repo_path) + 1:] if key != repo_path else "": digest
                    for key, digest in repo.items() if key == repo_path or key.startswith(repo_path + "/")}
        part = os.path.join(tree, inner_path) if inner_path else tree
        have = running_files(part) if os.path.lexists(part) else None
        if not expected:
            continue
        if have is None:
            result["missing"] += len(expected)
            lines.append("MISSING %s %s (not in the running tree)" % (name, repo_path))
            continue
        for inner, digest in sorted(expected.items()):
            if skipped(service, inner):
                continue
            full = repo_path + "/" + inner if inner else repo_path
            result["files"] += 1
            if inner not in have:
                result["missing"] += 1
                lines.append("MISSING %s %s" % (name, full))
                continue
            try:
                with open(have[inner], "rb") as handle:
                    same = digest_stream(handle) == digest
            except OSError:
                result["unreadable"] += 1
                lines.append("UNREADABLE %s %s" % (name, full))
                continue
            if not same:
                result["differ"] += 1
                lines.append("DIFF %s %s" % (name, full))
        if service.get("runtime_root"):
            continue  # state files live beside the code; only the repository's files are compared
        for inner in sorted(set(have) - set(expected)):
            if inner.split("/", 1)[0] in service.get("staged", ()):
                continue
            result["extra"] += 1
            if show_extra:
                lines.append("EXTRA %s %s" % (name, (repo_path + "/" + inner) if inner else repo_path))
    result["state"] = "MATCH" if not (result["differ"] or result["missing"]) else "DIFF"
    if result["unreadable"] and result["state"] == "MATCH":
        result["state"] = "UNVERIFIABLE"
    out.extend(lines)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only comparison of the running trees with a commit.")
    parser.add_argument("--ops-checkout", default=os.environ.get("PADIEM_COM2_OPS_CHECKOUT", ""))
    parser.add_argument("--sha", default="")
    parser.add_argument("--services", default=",".join(SERVICES))
    parser.add_argument("--root", action="append", default=[], metavar="SERVICE=PATH")
    parser.add_argument("--show-extra", action="store_true")
    parser.add_argument("--fail-on-extra", action="store_true")
    args = parser.parse_args(argv)
    git = os.environ.get("PADIEM_COM2_GIT", "git")
    names = [item.strip() for item in args.services.split(",") if item.strip()]
    overrides = dict(item.split("=", 1) for item in args.root if "=" in item)
    try:
        unknown = [name for name in names if name not in SERVICES]
        if unknown or not args.ops_checkout:
            raise Unverifiable("unknown service %s or no --ops-checkout given" % (unknown or "-"))
        commit = git_run(git, args.ops_checkout, "rev-parse", "--verify", (args.sha or "HEAD") + "^{commit}")
        wanted = sorted({part[1] for name in names for part in SERVICES[name]["parts"]})
        repo = repo_hashes(git, args.ops_checkout, commit, wanted)
    except (Unverifiable, OSError, subprocess.SubprocessError) as stop:
        print("RUNNING_TREES=UNVERIFIABLE reason=%s" % brief(str(stop)))
        return 2
    print("RUNNING_TREE_CHECK sha=%s services=%s" % (commit, ",".join(names)))
    totals = {"differ": 0, "missing": 0, "extra": 0, "unreadable": 0}
    lines: list = []
    for name in names:
        service = SERVICES[name]
        root = overrides.get(name) or os.environ.get(service["env"], service["default"])
        found = check_service(name, service, root, repo, args.show_extra, lines)
        print("RUNNING_TREE service=%s state=%s files=%d differ=%d missing=%d extra=%d"
              % (name, found["state"], found["files"], found["differ"], found["missing"], found["extra"]))
        for key in totals:
            totals[key] += found[key]
    for line in lines:
        print(line)
    if totals["differ"] or totals["missing"] or (args.fail_on_extra and totals["extra"]):
        print("RUNNING_TREES=DIFF differ=%d missing=%d extra=%d" % (totals["differ"], totals["missing"], totals["extra"]))
        return 1
    if totals["unreadable"]:
        print("RUNNING_TREES=UNVERIFIABLE unreadable=%d" % totals["unreadable"])
        return 2
    print("RUNNING_TREES=MATCH extra=%d" % totals["extra"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
