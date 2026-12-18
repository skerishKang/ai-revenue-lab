"""#5002: the live B14 candidate gate must probe the CURRENT owner-pinned routes.

The gate's live evidence has to describe the route the product actually
serves. It used to probe a model that had already left the Free grade roster
(and that the owner excluded from execution candidates), so the gate could
make a live provider call to a model no product route selects, and its "two
owner routes" evidence did not match the declared Free pair.

#7238 moved the owner-decided route values out of the repository into the
private registry. The serving B14 detail carries the Free primary and its
ordered fallback roster to a proven caller, so the gate reads the pair from
there and this contract binds the gate to that response. The repository
carries no model value to drift against policy.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import textwrap
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "b14-production-deploy-gate.yml"
PROBE_SCRIPT = ROOT / ".github" / "scripts" / "b14_real_model_call_smoke.py"


def _load_probe_script():
    spec = importlib.util.spec_from_file_location("b14_real_model_call_smoke_5002", PROBE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _model_probe_block() -> str:
    """The candidate gate's live model-probe script, not the workflow prose."""
    text = WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"<<'PY_MODEL'\n(.*?)\n\s*PY_MODEL\b", text, re.S)
    assert match is not None, "candidate PY_MODEL block not found"
    return textwrap.dedent(match.group(1))


def _probed_models() -> list[str]:
    """Model ids hardcoded in the candidate probe loop (must stay empty)."""
    tree = ast.parse(_model_probe_block())
    for node in ast.walk(tree):
        if not isinstance(node, ast.For):
            continue
        if not isinstance(node.target, (ast.Tuple, ast.List)):
            continue
        targets = [name.id for name in node.target.elts if isinstance(name, ast.Name)]
        if "model" not in targets or not isinstance(node.iter, (ast.Tuple, ast.List)):
            continue
        models = []
        for entry in node.iter.elts:
            if not isinstance(entry, (ast.Tuple, ast.List)) or not entry.elts:
                continue
            value = entry.elts[0]
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                models.append(value.value)
        return models
    return []


def test_the_gate_probes_the_declared_free_primary_and_first_fallback() -> None:
    smoke = _load_probe_script()
    authority = {
        "tier_routes": {"free": "fixture/primary"},
        "conversation_tier_rosters": {"free": ["fixture/fallback", "fixture/second"]},
    }
    assert smoke.candidate_probe_models(authority) == ("fixture/primary", "fixture/fallback")

    block = _model_probe_block()
    assert "from b14_real_model_call_smoke import run_candidate_probe, urlopen_transport" in block
    assert "ok, lines = run_candidate_probe(" in block
    assert "for line in lines:" in block
    text = WORKFLOW.read_text(encoding="utf-8")
    assert 'python3 - "$preview" "$work/models.json" <<\'PY_MODEL\'' in text


def _probe_transport(responses):
    calls = []

    def call(url, body, headers, timeout):
        calls.append((url, body, headers, timeout))
        item = responses[len(calls) - 1]
        if isinstance(item, BaseException):
            raise item
        return item

    call.calls = calls
    return call


def _authority():
    return {
        "tier_routes": {"free": "fixture/primary"},
        "conversation_tier_rosters": {"free": ["fixture/fallback", "fixture/second"]},
    }


def _answer(status=200, content="pong"):
    return status, json.dumps({
        "choices": [{"message": {"role": "assistant", "content": content}}],
    }).encode("utf-8")


def _assert_value_free(lines, *models):
    text = "\n".join(lines)
    for model in models:
        assert model not in text
    return text


def test_both_roles_pass_and_the_probe_records_only_roles() -> None:
    smoke = _load_probe_script()
    transport = _probe_transport([_answer(), _answer()])
    ok, lines = smoke.run_candidate_probe(
        _authority(), base_url="https://b14.example.test", transport=transport)
    assert ok is True
    text = _assert_value_free(lines, "fixture/primary", "fixture/fallback")
    assert "B14_CANDIDATE_MODEL_E2E=PASS role=primary code=ok" in text
    assert "B14_CANDIDATE_MODEL_E2E=PASS role=fallback code=ok" in text
    bodies = [json.loads(call[1]) for call in transport.calls]
    assert [body["model"] for body in bodies] == ["fixture/primary", "fixture/fallback"]


@pytest.mark.parametrize("status", [429, 500, 502, 503, 599])
def test_fallback_transient_status_passes_with_role_only(status) -> None:
    smoke = _load_probe_script()
    transport = _probe_transport([_answer(), (status, b"{}")])
    ok, lines = smoke.run_candidate_probe(
        _authority(), base_url="https://b14.example.test", transport=transport)
    assert ok is True
    text = _assert_value_free(lines, "fixture/primary", "fixture/fallback")
    assert "role=fallback transient=yes" in text
    assert "role=primary" in text


@pytest.mark.parametrize("error", [
    TimeoutError("upstream fixture/fallback timed out"),
    urllib.error.URLError(TimeoutError("fixture/fallback timeout")),
])
def test_fallback_timeout_passes_with_role_only(error) -> None:
    smoke = _load_probe_script()
    transport = _probe_transport([_answer(), error])
    ok, lines = smoke.run_candidate_probe(
        _authority(), base_url="https://b14.example.test", transport=transport)
    assert ok is True
    text = _assert_value_free(lines, "fixture/primary", "fixture/fallback")
    assert "B14_CANDIDATE_MODEL_E2E=PASS role=fallback transient=yes code=timeout" in text


@pytest.mark.parametrize("status", [429, 500, 503])
def test_primary_transient_status_still_fails(status) -> None:
    smoke = _load_probe_script()
    transport = _probe_transport([(status, b"{}")])
    ok, lines = smoke.run_candidate_probe(
        _authority(), base_url="https://b14.example.test", transport=transport)
    assert ok is False
    text = _assert_value_free(lines, "fixture/primary", "fixture/fallback")
    assert "B14_CANDIDATE_MODEL_E2E=FAIL role=primary" in text
    assert len(transport.calls) == 1


def test_primary_timeout_still_fails_with_role_only() -> None:
    smoke = _load_probe_script()
    transport = _probe_transport([TimeoutError("fixture/primary timeout")])
    ok, lines = smoke.run_candidate_probe(
        _authority(), base_url="https://b14.example.test", transport=transport)
    assert ok is False
    text = _assert_value_free(lines, "fixture/primary", "fixture/fallback")
    assert "B14_CANDIDATE_MODEL_E2E=FAIL role=primary code=timeout" in text


@pytest.mark.parametrize("status", [400, 401, 403, 404, 499])
def test_fallback_4xx_except_429_fails_with_role_only(status) -> None:
    smoke = _load_probe_script()
    transport = _probe_transport([_answer(), (status, b"{}")])
    ok, lines = smoke.run_candidate_probe(
        _authority(), base_url="https://b14.example.test", transport=transport)
    assert ok is False
    text = _assert_value_free(lines, "fixture/primary", "fixture/fallback")
    assert "B14_CANDIDATE_MODEL_E2E=FAIL role=fallback code=http_4xx" in text


@pytest.mark.parametrize("raw", [
    b"{not json",
    b"{}",
    json.dumps({"choices": []}).encode(),
    json.dumps({"choices": [{"message": {"content": "  "}}]}).encode(),
])
def test_fallback_malformed_or_empty_answer_fails_with_role_only(raw) -> None:
    smoke = _load_probe_script()
    transport = _probe_transport([_answer(), (200, raw)])
    ok, lines = smoke.run_candidate_probe(
        _authority(), base_url="https://b14.example.test", transport=transport)
    assert ok is False
    text = _assert_value_free(lines, "fixture/primary", "fixture/fallback")
    assert "B14_CANDIDATE_MODEL_E2E=FAIL role=fallback" in text


def test_probe_never_prints_or_raises_a_model_value() -> None:
    smoke = _load_probe_script()
    authority = {
        "tier_routes": {"free": "provider-a/secret-primary"},
        "conversation_tier_rosters": {"free": ["provider-b/secret-fallback"]},
    }
    error = RuntimeError("upstream echoed provider-a/secret-primary")
    transport = _probe_transport([error])
    ok, lines = smoke.run_candidate_probe(
        authority, base_url="https://b14.example.test", transport=transport)
    assert ok is False
    text = _assert_value_free(lines, "provider-a/secret-primary",
                              "provider-b/secret-fallback")
    assert "provider-a" not in text and "provider-b" not in text
    assert "secret-primary" not in text and "secret-fallback" not in text
    bad = {"tier_routes": {"free": "provider-a/secret-primary"},
           "conversation_tier_rosters": {"free": []}}
    ok, lines = smoke.run_candidate_probe(
        bad, base_url="https://b14.example.test", transport=transport)
    assert ok is False
    _assert_value_free(lines, "provider-a/secret-primary", "secret-primary")


@pytest.mark.parametrize("authority", [
    None,
    {},
    {"tier_routes": {}, "conversation_tier_rosters": {"free": ["fixture/fallback"]}},
    {"tier_routes": {"free": "fixture/primary"}, "conversation_tier_rosters": {"free": []}},
    {"tier_routes": {"free": "fixture/primary"}, "conversation_tier_rosters": {"free": ["bad id"]}},
])
def test_a_missing_or_unusable_declared_pair_fails_closed(authority) -> None:
    smoke = _load_probe_script()
    with pytest.raises(ValueError):
        smoke.candidate_probe_models(authority)


def test_the_gate_never_probes_an_owner_excluded_execution_candidate() -> None:
    """An excluded free model must never be a live probe candidate.

    The owner decision keeps the OpenCode Go free family out of every
    execution-candidate list, so a gate that probes one would make a live
    provider call to a model no product route may select.
    """

    assert _probed_models() == []
    excluded_provider = "opencode-go"
    for model in _probed_models():
        provider, _, tail = model.partition("/")
        assert not (provider == excluded_provider and tail.endswith("-free")), model


def test_the_chat_live_execution_path_names_no_owner_excluded_model() -> None:
    """No live Chat execution branch may hardcode an excluded model identity.

    A hardcoded identity for a model that left the grade roster silently
    changes the execution shape for that model, so the live path must not
    name one.
    """

    chat_client = ROOT / "apps" / "padiem-chat" / "app" / "b14_client.py"
    text = chat_client.read_text(encoding="utf-8")
    for model in re.findall(r'"([a-z0-9][\w.-]*/[\w.-]+)"', text):
        provider, _, tail = model.partition("/")
        if provider == "opencode-go" and tail.endswith("-free"):
            raise AssertionError(f"live Chat execution path names an excluded model: {model}")
