"""#8981 PR2: complete-run skill offers, explicit edit/approval and owner-only library."""
from pathlib import Path
import re

import pytest


ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "apps/padiem-chat/static"
SKILLS = (STATIC / "claw-account-skills.js").read_text(encoding="utf-8")
STREAM = (STATIC / "chat-streaming-module.js").read_text(encoding="utf-8")
PC_RUN = (STATIC / "chat-pc-run-module.js").read_text(encoding="utf-8")
LIBRARY = (STATIC / "library.js").read_text(encoding="utf-8")
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "claw-account-skills.css").read_text(encoding="utf-8")
LOCALE = (STATIC / "locale-account-skills.js").read_text(encoding="utf-8")


def test_assets_loaded_in_order_and_view_is_a_library_tab():
    assert INDEX.index('src="./locale-account-skills.js"') < INDEX.index('src="./locale.js"')
    assert INDEX.index('src="./library.js"') < INDEX.index('src="./claw-account-skills.js"')
    for token in ("librarySkillsTab", "librarySkillsPanel", "accountSkillList"):
        assert INDEX.count('id="' + token + '"') == 1
    assert 'href="./claw-account-skills.css"' in INDEX
    assert 'aria-labelledby="librarySkillsTab"' in INDEX
    assert 'role="tabpanel"' in INDEX


def test_only_completed_verified_pc_work_can_propose():
    assert 'value.stage !== "result"' in SKILLS
    assert 'refs.length < 2' in SKILLS
    assert 'RECEIPT.test(frame.dispatch_id' in SKILLS
    assert 'offered.has(runId)' in SKILLS
    assert 'observed.delete(runId)' in SKILLS
    assert 'run_id: runId' in SKILLS
    assert 'dispatch_ids: refs' in SKILLS
    assert 'api("/proposals", "POST"' in SKILLS
    assert 'if (!result.proposal' in SKILLS
    assert 'clawGeneralRequest && !signal?.aborted' in STREAM
    assert 'deps.applyStreamDone(article' in STREAM
    assert STREAM.index("deps.applyStreamDone(article") < STREAM.index("offerCompleted?.(article, pcProgressRunId)")
    assert 'observePcProgress?.(pcProgressRunId, value)' in STREAM
    assert 'value.pc_run_id !== runId' in SKILLS
    assert 'result.answer_source !== "pc_command_result"' in PC_RUN
    assert 'if (product === "claw")' in PC_RUN


def test_no_persistent_skill_until_explicit_approve():
    assert 'api("/approve", "POST"' in SKILLS
    assert 'approved: true' in SKILLS
    assert 'api("/reject", "POST"' in SKILLS
    assert 'api("/proposals", "PATCH"' in SKILLS
    assert 'proposal_id: proposal.proposal_id' in SKILLS
    assert 'digest: proposal.digest' in SKILLS
    assert 'confirmed = false' in SKILLS
    assert 'save.disabled = true' in SKILLS
    assert 'paintEditor(); // Server-redacted text is shown again before approval.' in SKILLS
    assert 'skill-review-not-saved' in SKILLS
    assert 'skill-review-redacted' in SKILLS
    assert 'if (sending || !confirmed) return' in SKILLS
    assert '"skill-review-saving"' in SKILLS


def test_library_is_owner_scoped_and_deletion_uses_product_dialog():
    assert 'window.PadiemConfirmDialog.confirm' in SKILLS
    assert 'window.confirm(' not in SKILLS
    assert re.search(r"(?<![.])\\bconfirm\\s*\\(", SKILLS) is None
    assert 'api("/" + encodeURIComponent(row.skill_id), "DELETE")' in SKILLS
    assert 'api("/" + encodeURIComponent(row.skill_id))' in SKILLS
    assert 'currentOwner() !== ownerIdentity' in SKILLS
    assert 'window.addEventListener("padiem:account-changed", reset)' in SKILLS
    assert 'window.addEventListener("padiem:auth-state", resetOwner)' in SKILLS
    assert 'rows = []' in SKILLS
    assert 'listGeneration +=' in SKILLS or 'listGeneration++' in SKILLS
    assert 'if (next === "skills")' in LIBRARY
    assert 'skillsPanel.hidden = activeTab !== "skills"' in LIBRARY
    assert "version=" not in SKILLS


def test_ui_text_is_not_interpreted_as_html_or_system_instruction():
    assert ".innerHTML" not in SKILLS
    assert ".insertAdjacentHTML" not in SKILLS
    assert "eval(" not in SKILLS
    assert "textContent" in SKILLS
    assert "review" in SKILLS
    assert not re.search("[가-힣]", SKILLS)
    assert ".innerHTML" not in STREAM.split("window.PadiemAccountSkills?.", 1)[-1]
    assert ".innerHTML" not in PC_RUN.split("window.PadiemAccountSkills?.", 1)[-1]


def test_new_style_sheet_does_not_override_other_component_rules():
    assert "!important" not in CSS
    assert "@media (max-width: 430px)" in CSS
    assert ".account-skill-offer" in CSS
    assert ".account-skill-library-item" in CSS
    assert "min-width: 0" in CSS
    assert "var(--text)" in CSS
    assert "var(--accent-contrast)" in CSS
    assert "--pc-pairing" not in CSS
    assert "--claw-memory" not in CSS


@pytest.mark.parametrize("key", (
    "skill-offer-title", "skill-review-not-saved", "skill-review-edit-check",
    "skill-review-saved", "skill-library-tab", "skill-library-delete-title",
    "skill-library-delete-note", "skill-review-redacted",
))
def test_new_copy_has_korean_and_english(key):
    assert LOCALE.count('"' + key + '"') == 2
    assert 'ko: {' in LOCALE and 'en: {' in LOCALE


def test_original_security_and_account_limits_remain_server_owned():
    routes = (ROOT / "apps/padiem-chat/app/account_skill_routes.py").read_text(encoding="utf-8")
    policy5225 = (ROOT / "apps/padiem-chat/tests/test_5225_logout_session_revocation.py").read_text(encoding="utf-8")
    policy8075 = (ROOT / "apps/padiem-chat/tests/test_8075_sidless_usage_zero.py").read_text(encoding="utf-8")
    assert "verified_run_steps(" in routes
    assert 'len(dispatch_ids) < 2' in (ROOT / "apps/padiem-chat/app/account_skill_contract.py").read_text(encoding="utf-8")
    assert "saved_output_list is None" in routes
    assert "test_no_sidless_session_cookie_outside_the_transition_contracts" in policy5225
    assert "test_no_sidless_create_session_token_usage_outside_policy_tests" in policy8075
