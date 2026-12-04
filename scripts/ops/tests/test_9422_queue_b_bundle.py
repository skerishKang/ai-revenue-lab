"""#9422 bundle-only checks: no implicit source-checkout crypto imports."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import sys


REPO = Path(__file__).resolve().parents[3]
SEND_FILES = (
    "scripts/ops/queue_b_snapshot.py",
    "scripts/ops/com2_backup.py",
    "apps/com2-backup/backup_contract.py",
)
CHAT_MODULES = (
    "app/pc_queue_failover_uncertain.py",
    "app/history_store_mesh_failover.py",
)


def test_sender_crypto_imports_from_standalone_bundle(tmp_path):
    root = tmp_path / "standalone"
    for rel in SEND_FILES:
        src, dst = REPO / rel, root / rel
        assert src.is_file(), rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    target = root / SEND_FILES[0]
    spec = importlib.util.spec_from_file_location("queue_b_bundle_only", target)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    crypto = module._crypto_module()
    assert Path(crypto.__file__).resolve() == (root / SEND_FILES[1]).resolve()
    assert Path(crypto.CONTRACT.__file__).resolve() == (
        root / SEND_FILES[2]).resolve()
    data = b"snapshot-content"
    cipher = crypto.encrypt_payload(
        data, b"a" * 32, "key-id", module.SERVICE, "20261204T120005Z"
    )
    restored, key_id = crypto.decrypt_payload(
        cipher, b"a" * 32, module.SERVICE, "20261204T120005Z",
        expected_key_id="key-id",
    )
    assert restored == data and key_id == "key-id"


def test_new_chat_modules_are_inside_existing_staged_app_tree():
    text = (REPO / "deploy/host-com2/chat/install.sh").read_text(encoding="utf-8")
    for item in CHAT_MODULES:
        assert (REPO / "apps/padiem-chat" / item).is_file(), item
    # The existing Chat bundle builder dereferences this app directory,
    # so these files need NO extra standalone module staging.
    assert 'apps/padiem-chat/app' in text


def test_code_agent_source_manifest_names_new_failover_module():
    source = REPO / "apps/korean-ai-code-agent/src/kagent/local_agent_queue_failover.py"
    manifest = REPO / "apps/korean-ai-code-agent/src/korean_ai_code_agent.egg-info/SOURCES.txt"
    assert source.is_file()
    assert "src/kagent/local_agent_queue_failover.py" in manifest.read_text(
        encoding="utf-8").splitlines()
