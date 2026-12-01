"""#261201: an account with a connector context row and no Google connection deletes completely.

PR-B gives a paired owner a connector context row. From then on the deletion's
workspace lookup answers that workspace, so the Google step runs for it. That
workspace holds no grant: the purge must count as done, so the deletion reports
complete and leaves nothing pending. The harness is the one #7557 uses: the real
Control Plane purge runtime over its real store; only the sealer and Google's
revoke endpoint are fakes.
"""
from __future__ import annotations

from test_7557_account_deletion_leftovers import (
    WORKSPACE,
    WorkspaceAuthority,
    _app,
    _delete,
    _existing,
    _pending,
    _session,
)

NEW_WORKSPACE = "workspace.new.member.1"


def test_a_context_row_without_google_grants_completes_the_deletion(tmp_path, monkeypatch):
    _session(monkeypatch)
    db, accounts, app, settings, bucket, google, objects = _app(
        tmp_path, authority=WorkspaceAuthority(workspace=NEW_WORKSPACE))
    grants_before = google.rows(WORKSPACE)

    response = _delete(app, settings, accounts["deleter"])

    assert response.status_code == 200, response.text
    assert response.json()["cleanup"] == {"complete": True, "pending": 0, "shared_login_pending": False}
    assert _existing(bucket, objects["mine"]) == []
    # The Google step ran for the new workspace and found nothing to revoke.
    assert google.calls == [{"workspace_ref": NEW_WORKSPACE}]
    assert google.revoke.tokens == []
    # Another workspace's grants are untouched.
    assert google.rows(WORKSPACE) == grants_before
    assert _pending(db) == 0


def test_without_a_google_port_the_deletion_waits_instead_of_guessing(tmp_path, monkeypatch):
    """A host with no Google binding cannot ask whether the workspace holds grants.

    It must not call the deletion complete then: the item waits for a bound host,
    and no Google call is made from here.
    """
    _session(monkeypatch)
    db, accounts, app, settings, bucket, google, objects = _app(
        tmp_path, authority=WorkspaceAuthority(workspace=NEW_WORKSPACE))
    app.state.google_oauth_workspace_truth = None

    response = _delete(app, settings, accounts["deleter"])

    assert response.status_code == 200, response.text
    assert response.json()["cleanup"] == {"complete": False, "pending": 1, "shared_login_pending": False}
    assert _pending(db) == 1
    assert google.calls == []
