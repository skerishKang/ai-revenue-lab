"""#9658/#9743: shipped static sources behind the memory type-label tests.

The Node behavior tests in test_9658_memory_type_label_node load the
modules themselves; this helper only answers the three source questions
the last test pins (the memory module no longer compares against the
English fallback sentence, the locale lookup still echoes the key, and
uiT answers ``return key;`` exactly once). Keeping the file reads here
keeps test files from asserting on raw static text (#8060/#9743).
"""

from __future__ import annotations

from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "static"

FALLBACK_SENTENCE = "Unable to update this Claw status. Please try again."
LOCALE_LOOKUP = "labels[locale][key] || labels.ko[key] || key"


def memory_module_js() -> str:
    return (STATIC / "chat-memory-module.js").read_text(encoding="utf-8")


def locale_js() -> str:
    return (STATIC / "locale.js").read_text(encoding="utf-8")


def core_module_js() -> str:
    return (STATIC / "chat-core-module.js").read_text(encoding="utf-8")


def memory_module_has_fallback_sentence() -> bool:
    return FALLBACK_SENTENCE in memory_module_js()


def locale_lookup_present() -> bool:
    return LOCALE_LOOKUP in locale_js()


def core_ui_t_return_key_count() -> int:
    core = core_module_js()
    return core[core.index("function uiT(") : core.index("function idleNote(")].count(
        "return key;"
    )
