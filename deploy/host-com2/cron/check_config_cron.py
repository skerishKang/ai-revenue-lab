"""systemd ExecCondition for the COM2 cron: booleans only, never env values.

The timer's only job is to call `app.local_cron` in the host mode. This gate
answers whether the profile and the process environment actually describe that
host, so a staging timer can never tick against the production data root (or the
8797 queue) by a copied .env file, and a production timer can never tick against
the staging pair.

Printing stays boolean + stable reason code: an env file holds a session secret
and this output lands in the journal.
"""
import os
import sys
from pathlib import Path

FLAGS = {"1", "true", "yes", "on"}
PROFILES = {
    "staging": {
        "data_root": "/mnt/d/padiem/chat-staging",
        "queue_origin": "http://127.0.0.1:8830",
        "public_prefix": "https://chat-com2-staging.",
    },
    "production": {
        "data_root": "/mnt/d/padiem/chat-com2",
        "queue_origin": "http://127.0.0.1:8797",
        "public_prefix": "https://chat.",
    },
}
# The existing scheduled execution needs these service bindings. The gate names
# each missing variable exactly in its reason, never its value.
REQUIRED_SCHEDULER_ENV = (
    "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN",
    "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET",
    "PADIEM_CHAT_LOCAL_P01_ENGINE_ORIGIN",
    "PADIEM_CHAT_LOCAL_P01_CALLER_ID",
    "PADIEM_CHAT_LOCAL_P01_ENGINE_CREDENTIAL",
)


def _flag(name, default="false"):
    return os.environ.get(name, default).strip().lower() in FLAGS


def _text(name):
    return str(os.environ.get(name, "")).strip()


def _same_directory(left, right):
    """Whether two written paths name the same directory.

    The COM2 host reaches its data root by two names: the host env names
    ``/opt/padiem/chat-com2/data`` while this profile names the stable
    ``/mnt/d/padiem/chat-com2``, which is a symlink to it. Comparing the
    strings refused that pair (``data_root_mismatch`` on the real host), so the
    comparison resolves both sides first. A staging path and a production path
    stay distinct directories after resolution, so one profile can never adopt
    the other's data root.
    """
    if not left or not right:
        return False
    try:
        return Path(os.path.realpath(left)) == Path(os.path.realpath(right))
    except OSError:
        return False


def ready():
    """Return ``(ok, reason)``; the reason is a stable code, never a value."""

    profile = _text("CRON_PROFILE")
    expected = PROFILES.get(profile)
    if expected is None:
        return False, "profile_unknown"
    if not _flag("PADIEM_CHAT_CPYTHON_HOST"):
        return False, "host_flag_off"
    if _flag("PADIEM_LOCAL_DEV"):
        return False, "local_dev_on"
    data_dir = _text("PADIEM_CHAT_LOCAL_DATA_DIR")
    if not _same_directory(data_dir, expected["data_root"]):
        return False, "data_root_mismatch"
    unit_root = _text("CRON_EXPECTED_DATA_ROOT")
    if unit_root and not _same_directory(unit_root, expected["data_root"]):
        return False, "unit_data_root_mismatch"
    root = Path(expected["data_root"])
    if not root.is_dir() or not os.access(root, os.W_OK):
        return False, "data_root_unusable"
    missing = [name for name in REQUIRED_SCHEDULER_ENV if not _text(name)]
    if missing:
        return False, "missing:" + ",".join(missing)
    if not _flag("PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED"):
        return False, "automation_scheduler_disabled"
    public = _text("PADIEM_CHAT_PUBLIC_BASE_URL")
    if not public.startswith(expected["public_prefix"]) or public.endswith("/"):
        return False, "public_origin_mismatch"
    if len(_text("PADIEM_CHAT_SESSION_SECRET")) < 32:
        return False, "session_secret_short"
    queue = _text("PC_QUEUE_ORIGIN").rstrip("/")
    if queue != expected["queue_origin"]:
        return False, "queue_origin_mismatch"
    if _text("CRON_EXPECTED_QUEUE_ORIGIN") and _text("CRON_EXPECTED_QUEUE_ORIGIN").rstrip(
        "/"
    ) != expected["queue_origin"]:
        return False, "unit_queue_origin_mismatch"
    return True, "ready"


if __name__ == "__main__":
    ok, reason = ready()
    print(f"CRON_CONFIG_READY={'1' if ok else '0'} reason={reason}")
    sys.exit(0 if ok else 1)
