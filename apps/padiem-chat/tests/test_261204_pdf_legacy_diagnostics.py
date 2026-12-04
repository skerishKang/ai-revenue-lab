"""The legacy document child reports missing runtime components without leaking stderr."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.claw_pc_read_command import pc_read_chunk_command
from padiem_ai_core.pc_chunk_result import pc_chunk_projection
from padiem_ai_core.tool_runtime import ToolHandlerError

PS = shutil.which("powershell.exe") or shutil.which("powershell")
ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.skipif(not PS, reason="PowerShell required")
@pytest.mark.parametrize("missing,code", [
    ("kagent", "legacy_kagent_missing"),
    ("padiem_ai_core", "legacy_core_missing"),
    ("kagent.pc_document_binary_wire", "legacy_parser_module_missing"),
    ("pypdf", "legacy_pdf_dependency_missing"),
])
def test_legacy_missing_module_returns_specific_code(tmp_path, missing, code):
    # The probe uses the same Python as the child. A test-only sitecustomize
    # simulates one missing module, without touching an installed runtime.
    (tmp_path / "sitecustomize.py").write_text(
        "import importlib.util\n"
        "_original = importlib.util.find_spec\n"
        "def find_spec(name, package=None):\n"
        f"    if name == {missing!r}:\n"
        "        return None\n"
        "    return _original(name, package)\n"
        "importlib.util.find_spec = find_spec\n", encoding="utf-8",
    )
    (tmp_path / "test.pdf").write_bytes(b"not a PDF; no source should be read by the missing runtime")
    script = pc_read_chunk_command(root=str(tmp_path), relative="test.pdf",
                                   page=1, page_count=1, parser_ready=False)
    path = tmp_path / "read.ps1"
    path.write_text(script, encoding="utf-8-sig")
    env = os.environ.copy()
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env["PYTHONPATH"] = os.pathsep.join(map(str, (
        tmp_path, ROOT / "apps/korean-ai-code-agent/src",
        ROOT / "packages/padiem-ai-core",
    )))
    result = subprocess.run(
        [PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
        env=env, capture_output=True, check=True, timeout=60,
    )
    assert json.loads(result.stdout.decode("utf-8-sig")) == {"ok": False, "error": code}


@pytest.mark.parametrize("code,detail", [
    ("legacy_python_missing", "Python"),
    ("legacy_kagent_missing", "kagent"),
    ("legacy_core_missing", "padiem_ai_core"),
    ("legacy_parser_module_missing", "pc_document_binary_wire"),
    ("legacy_pdf_dependency_missing", "pypdf"),
    ("legacy_parser_execution_failed", "Python"),
    ("parser_version_mismatch", "버전"),
])
def test_projection_preserves_safe_explanations(code, detail):
    with pytest.raises(ToolHandlerError) as caught:
        pc_chunk_projection(json.dumps({"ok": False, "error": code}), page=1, page_count=1)
    assert caught.value.code == "pc_chunk_" + code
    assert detail in str(caught.value)


def test_mcp_job_refusal_explains_missing_kagent(monkeypatch):
    from app import mcp_pc_read_chunk_result as chunk
    from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
    async def limits(*args):
        return MEMBER_LIMITS
    async def original(*args, **kwargs):
        return '{"ok":false,"error":"legacy_kagent_missing"}'
    monkeypatch.setattr(chunk, "verified_pc_tool_limits", limits)
    monkeypatch.setattr(chunk, "_read_original", original)
    run = "run_test"
    ref = run + ":read_file_chunk:1"
    private = {"job_operation": {"op": "read_chunk", "selectors": {"page": 1, "page_count": 1}},
               "tool_request_ref": ref, "run_id": run, "user_id": "owner",
               "dispatch_id": "dispatch_test", "_mcp_start_tool": "pc_read"}
    dispatch = {"run_id": run, "dispatch_id": "dispatch_test", "tool_request_ref": ref,
                "state": "done", "termination": "exited", "exit_code": 0}
    result = asyncio.run(chunk.read_chunk_job_result(
        SimpleNamespace(), identity={"user_id": "owner"}, private=private,
        dispatch=dispatch, run={"run_id": run}))
    assert result["status"] == "unavailable"
    assert result["code"] == "pc_chunk_legacy_kagent_missing"
    assert "kagent" in result["answer"]
    assert not result["output"]