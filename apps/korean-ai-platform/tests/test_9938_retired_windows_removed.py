"""#9938: the four retired product windows are gone from pilot and factory."""
from __future__ import annotations

from pathlib import Path

from app.factory import create_app

PILOT_DIR = Path(__file__).resolve().parents[1] / "app" / "pilot"
RETIRED_MODULES = (
    "translate.py",
    "translate_runtime.py",
    "translate_routes.py",
    "languages.py",
    "scout_draft.py",
    "scout_draft_runtime.py",
    "scout_draft_routes.py",
    "community_moderation.py",
    "community_moderation_runtime.py",
    "community_moderation_routes.py",
    "lovetree_assistant.py",
    "lovetree_assistant_runtime.py",
    "lovetree_assistant_routes.py",
    "lovetree_assistant_find.py",
    "lovetree_assistant_screen.py",
)
RETIRED_PATHS = {
    "/api/pilot/v1/tasks/translate",
    "/api/pilot/v1/tasks/scout_draft",
    "/api/pilot/v1/tasks/community_moderation",
    "/api/pilot/v1/tasks/lovetree_assistant",
}


def test_pilot_has_no_retired_window_modules():
    present = [name for name in RETIRED_MODULES if (PILOT_DIR / name).exists()]
    assert present == []
    for prefix in ("translate", "scout_draft", "community_moderation", "lovetree_assistant"):
        assert list(PILOT_DIR.glob(prefix + "*.py")) == []
    assert (PILOT_DIR / "generic_task.py").is_file()
    assert (PILOT_DIR / "generic_task_runtime.py").is_file()
    assert (PILOT_DIR / "generic_task_shared.py").is_file()


def test_factory_has_no_retired_window_routes():
    app = create_app()
    paths = {getattr(route, "path", "") for route in app.router.routes}
    assert not (paths & RETIRED_PATHS)
    assert "/api/pilot/v1/tasks/generic" in paths
    assert "/api/pilot/v1/scan-pages/read" in paths
