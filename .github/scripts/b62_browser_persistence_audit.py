from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
STATIC_ROOT = ROOT / "apps" / "padiem-chat" / "static"
SCAN_SUFFIXES = {".html", ".js"}

FORBIDDEN = {
    "localStorage": re.compile(r"\blocalStorage\b"),
    "sessionStorage": re.compile(r"\bsessionStorage\b"),
    "indexedDB": re.compile(r"\bindexedDB\b"),
    "document.cookie": re.compile(r"\bdocument\s*\.\s*cookie\b"),
    "cookieStore": re.compile(r"\bcookieStore\b"),
    "serviceWorker": re.compile(r"\bnavigator\s*\.\s*serviceWorker\b|\bServiceWorkerRegistration\b"),
    "CacheStorage": re.compile(
        r"\bCacheStorage\b|\b(?:window\s*\.\s*)?caches\s*\.\s*(?:open|put|match|delete|keys)\s*\("
    ),
}

# #5015 Android sign-in return: the WebView completes Google in a Custom Tab
# whose cookies never reach it, so the WebView holds the one-time claim secret
# across a page recreation. That is the only persistence this gate may accept,
# in one file, under one reviewed key, through one exact call shape.
HANDOFF_FILE = "apps/padiem-chat/static/app.js"
HANDOFF_DECLARATION = 'const ANDROID_HANDOFF_STORAGE_KEY = "padiem.androidHandoff.v1";'
HANDOFF_USAGE = re.compile(
    r"window\.sessionStorage\.(?:getItem|setItem|removeItem)\(\s*ANDROID_HANDOFF_STORAGE_KEY\b"
)

# #5034 Web Push: the owner decision of 2026-10-23 allows the service worker
# that Web Push requires. Web Push has no alternative -- PushManager.subscribe()
# needs a registered service worker to receive a push -- so the gate keeps every
# other browser-persistence primitive forbidden and accepts exactly ONE reviewed
# client file, under ONE reviewed service-worker path, through a closed set of
# exact call shapes. The service worker itself stores nothing: it holds no
# cache, no storage and no user state, and it is scanned like every other file.
PUSH_CLIENT_FILE = "apps/padiem-chat/static/claw-push.js"
PUSH_CLIENT_DECLARATION = 'const PADIEM_PUSH_SW_PATH = "/push-sw.js";'
PUSH_CLIENT_USAGE = re.compile(
    r"navigator\.serviceWorker\.(?:register\(\s*PADIEM_PUSH_SW_PATH\s*\)|ready\b|getRegistration\(\))"
)
PUSH_SW_FILE = "apps/padiem-chat/static/push-sw.js"

# #7459 owner decision 2026-11-11: the first paint of the account row may start
# from "was this browser signed in a moment ago". That is a UI-state hint, not
# data: ONE key, ONE file, ONE boolean value ("1"), read/removed by exact call
# shapes. No name, email, id, token, conversation or memory is ever written, and
# a confirmed sign-out removes the key. Every other localStorage use stays a
# violation.
AUTH_HINT_FILE = "apps/padiem-chat/static/auth-session.js"
AUTH_HINT_DECLARATION = 'const LAST_SIGNED_IN_KEY = "padiem.chat.auth.lastSignedIn";'
AUTH_HINT_USAGE = re.compile(
    r'window\.localStorage\.(?:getItem\(\s*LAST_SIGNED_IN_KEY\s*\)'
    r'|removeItem\(\s*LAST_SIGNED_IN_KEY\s*\)'
    r'|setItem\(\s*LAST_SIGNED_IN_KEY\s*,\s*"1"\s*\))'
)

# 2026-12-02 owner decision: the recent-conversations list starts folded and is read from
# the server only when it is opened, and the browser remembers whether the person opened
# it. That is a UI-state hint, not data: ONE key, ONE file, ONE boolean ("1" opened,
# "0" folded), exact call shapes. No name, id, title, conversation or token is ever
# written. Every other localStorage use stays a violation.
SIDEBAR_MEMORY_FILE = "apps/padiem-chat/static/sidebar-memory.js"
SIDEBAR_MEMORY_DECLARATION = 'const HISTORY_EXPANDED_KEY = "padiem.chat.sidebar.historyExpanded";'
SIDEBAR_MEMORY_USAGE = re.compile(
    r'window\.localStorage\.(?:getItem\(\s*HISTORY_EXPANDED_KEY\s*\)'
    r'|setItem\(\s*HISTORY_EXPANDED_KEY\s*,\s*"[01]"\s*\))'
)

# #10265 / #10271 owner decision: the language button remembers one picked
# language value. That is a UI setting, not data: ONE key, ONE file, TWO
# literal values ("ko" and "en"), exact call shapes. No variable, third value,
# remove or clear is accepted. Every other localStorage use stays a violation.
LOCALE_FILE = "apps/padiem-chat/static/locale.js"
LOCALE_DECLARATION = 'const LOCALE_STORAGE_KEY = "padiem.chat.locale";'
LOCALE_USAGE = re.compile(
    r'window\.localStorage\.(?:getItem\(\s*LOCALE_STORAGE_KEY\s*\)'
    r'|setItem\(\s*LOCALE_STORAGE_KEY\s*,\s*"(?:ko|en)"\s*\))'
)

# #9646 owner decision: the Glass background-motion choice is a user setting
# that must survive opening a fresh tab or bookmark, which the bgmotion URL
# parameter alone cannot do. It is a UI-state flag, not data: ONE key, TWO
# reviewed files (the pre-paint reader and the control owner), ONE closed
# value set ("on"/"off"), exact call shapes. Every read/write still sits in
# try/catch so blocked storage falls back to the URL parameter. The other
# Glass appearance choices (variant/mask/speed) keep URL-only persistence.
BG_MOTION_FILES = {
    "apps/padiem-chat/static/theme-init.js",
    "apps/padiem-chat/static/theme.js",
}
BG_MOTION_DECLARATION = 'var GLASS_BG_MOTION_KEY = "padiem.glass.bgMotion";'
BG_MOTION_USAGE = re.compile(
    r'window\.localStorage\.(?:getItem\(\s*GLASS_BG_MOTION_KEY\s*\)'
    r'|setItem\(\s*GLASS_BG_MOTION_KEY\s*,\s*"(?:on|off)"\s*\))'
)


def _line_slice(text: str, start: int) -> tuple[int, str]:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    if line_end == -1:
        line_end = len(text)
    return text.count("\n", 0, start) + 1, text[line_start:line_end]


def _is_reviewed_handoff(relative: str, text: str, start: int, declaration_count: int) -> bool:
    if relative != HANDOFF_FILE or declaration_count != 1 or HANDOFF_DECLARATION not in text:
        return False
    _line_number, line = _line_slice(text, start)
    return bool(HANDOFF_USAGE.search(line))


def _is_reviewed_auth_hint(relative: str, text: str, start: int, declaration_count: int) -> bool:
    """#7459: the one reviewed boolean sign-in hint, one key, closed call shapes."""

    if relative != AUTH_HINT_FILE or declaration_count != 1:
        return False
    if AUTH_HINT_DECLARATION not in text:
        return False
    _line_number, line = _line_slice(text, start)
    return bool(AUTH_HINT_USAGE.search(line))


def _is_reviewed_sidebar_memory(relative: str, text: str, start: int, declaration_count: int) -> bool:
    """2026-12-02: the one reviewed folded/opened flag of the recent list."""

    if relative != SIDEBAR_MEMORY_FILE or declaration_count != 1:
        return False
    if SIDEBAR_MEMORY_DECLARATION not in text:
        return False
    _line_number, line = _line_slice(text, start)
    return bool(SIDEBAR_MEMORY_USAGE.search(line))


def _is_reviewed_locale(relative: str, text: str, start: int, declaration_count: int) -> bool:
    """#10265 / #10271: the one reviewed language value, one key, literal ko/en shapes."""

    if relative != LOCALE_FILE or declaration_count != 1:
        return False
    if LOCALE_DECLARATION not in text:
        return False
    _line_number, line = _line_slice(text, start)
    return bool(LOCALE_USAGE.search(line))


def _is_reviewed_bg_motion(relative: str, text: str, start: int, declaration_count: int) -> bool:
    """#9646: the one reviewed background-motion flag, one key, closed shapes."""

    if relative not in BG_MOTION_FILES or declaration_count != 1:
        return False
    if BG_MOTION_DECLARATION not in text:
        return False
    _line_number, line = _line_slice(text, start)
    return bool(BG_MOTION_USAGE.search(line))


def _is_reviewed_push_client(relative: str, text: str, start: int, declaration_count: int) -> bool:
    """#5034: the one reviewed Web Push client, one path, closed call shapes."""

    if relative != PUSH_CLIENT_FILE or declaration_count != 1:
        return False
    if PUSH_CLIENT_DECLARATION not in text:
        return False
    _line_number, line = _line_slice(text, start)
    return bool(PUSH_CLIENT_USAGE.search(line))



def _files() -> list[Path]:
    return sorted(
        path
        for path in STATIC_ROOT.rglob("*")
        if path.is_file() and path.suffix.lower() in SCAN_SUFFIXES
    )


def _line_number(text: str, start: int) -> int:
    return text.count("\n", 0, start) + 1


def main() -> None:
    if not STATIC_ROOT.is_dir():
        raise SystemExit(f"missing B62 static root: {STATIC_ROOT.relative_to(ROOT)}")

    files = _files()
    if not files:
        raise SystemExit("no B62 static HTML/JS files found")

    violations: list[str] = []
    counts = {name: 0 for name in FORBIDDEN}
    handoff_allowances = 0
    push_client_allowances = 0
    auth_hint_allowances = 0
    sidebar_memory_allowances = 0
    locale_allowances = 0
    bg_motion_allowances = 0

    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        declarations = text.count(HANDOFF_DECLARATION)
        push_declarations = text.count(PUSH_CLIENT_DECLARATION)
        hint_declarations = text.count(AUTH_HINT_DECLARATION)
        memory_declarations = text.count(SIDEBAR_MEMORY_DECLARATION)
        locale_declarations = text.count(LOCALE_DECLARATION)
        bg_motion_declarations = text.count(BG_MOTION_DECLARATION)

        for name, pattern in FORBIDDEN.items():
            for match in pattern.finditer(text):
                if name == "sessionStorage" and _is_reviewed_handoff(
                    relative, text, match.start(), declarations
                ):
                    handoff_allowances += 1
                    continue
                if name == "localStorage" and _is_reviewed_auth_hint(
                    relative, text, match.start(), hint_declarations
                ):
                    auth_hint_allowances += 1
                    continue
                if name == "localStorage" and _is_reviewed_sidebar_memory(
                    relative, text, match.start(), memory_declarations
                ):
                    sidebar_memory_allowances += 1
                    continue
                if name == "localStorage" and _is_reviewed_locale(
                    relative, text, match.start(), locale_declarations
                ):
                    locale_allowances += 1
                    continue
                if name == "localStorage" and _is_reviewed_bg_motion(
                    relative, text, match.start(), bg_motion_declarations
                ):
                    bg_motion_allowances += 1
                    continue
                if name == "serviceWorker" and _is_reviewed_push_client(
                    relative, text, match.start(), push_declarations
                ):
                    push_client_allowances += 1
                    continue
                counts[name] += 1
                line = _line_number(text, match.start())
                violations.append(f"{relative}:{line}: forbidden browser persistence primitive: {name}")

    if violations:
        raise SystemExit(
            "B62 browser persistence privacy audit FAILED:\n- " + "\n- ".join(violations)
        )

    print("B62 browser persistence privacy audit: PASS")
    print(f"scanned_files={len(files)}")
    for name in sorted(counts):
        print(f"{name}=0")
    print(f"android_handoff_storage_lines={handoff_allowances}")
    print(f"android_handoff_scope={HANDOFF_FILE}:padiem.androidHandoff.v1")
    print(f"auth_hint_storage_lines={auth_hint_allowances}")
    print(f"auth_hint_scope={AUTH_HINT_FILE}:padiem.chat.auth.lastSignedIn=\"1\"")
    print(f"sidebar_memory_storage_lines={sidebar_memory_allowances}")
    print(f"sidebar_memory_scope={SIDEBAR_MEMORY_FILE}:padiem.chat.sidebar.historyExpanded=0|1")
    print(f"locale_storage_lines={locale_allowances}")
    print(f"locale_scope={LOCALE_FILE}:padiem.chat.locale=\"ko\"|\"en\"")
    print(f"bg_motion_storage_lines={bg_motion_allowances}")
    print("bg_motion_scope=apps/padiem-chat/static/theme-init.js,apps/padiem-chat/static/theme.js:padiem.glass.bgMotion=on|off")
    print(f"web_push_service_worker_lines={push_client_allowances}")
    print(f"web_push_client_scope={PUSH_CLIENT_FILE}:{PUSH_CLIENT_DECLARATION}")
    print(f"web_push_service_worker={PUSH_SW_FILE}")
    print("server_side_D1_persistence=outside_this_gate")
    print("product_source_mutation=0")


if __name__ == "__main__":
    main()
