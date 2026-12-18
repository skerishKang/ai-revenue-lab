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
import re
import textwrap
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
    assert "from b14_real_model_call_smoke import candidate_probe_models" in block
    assert "primary, fallback = candidate_probe_models(authority)" in block
    assert "for model, user_text, max_tokens in ((primary," in block
    assert "(fallback," in block
    text = WORKFLOW.read_text(encoding="utf-8")
    assert 'python3 - "$preview" "$work/models.json" <<\'PY_MODEL\'' in text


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
