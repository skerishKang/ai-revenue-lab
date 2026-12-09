from __future__ import annotations

from css_rules import find_rules_with_selector, parse_rules

# #8060 52차: the shipped sources are read in _support; these tests receive
# the texts and assert the same contracts — no static reads in this module.
from _support.glass_reading_calm import (
    APP,
    CONV,
    PORTRAIT,
    READING,
    THEME,
)


def test_glass_mode_is_projected_from_explicit_app_conversation_state() -> None:
    # Reading must stay derived from the explicit shell state — never from a
    # scroll or pointer heuristic. It now covers a live Claw thread as well,
    # because a Claw turn is stored in the same conversation as a Chat turn.
    assert 'if(shell.dataset.state==="chat") return "reading";' in THEME
    assert '.claw-workspace[data-view="general"] ~ .conversation' in THEME
    assert 'conv.querySelector("#messageList .message")' in THEME
    assert 'return "home";' in THEME
    assert 'root.setAttribute("data-glass-mode",mode);' in THEME
    assert 'attributeFilter:["data-state"]' in THEME
    assert 'deps.shell.dataset.state = "chat";' in CONV
    assert 'deps.shell.dataset.state = "home";' in CONV


def test_glass_reading_suppresses_old_scroll_travel_but_accepts_answer_activity() -> None:
    assert 'var answerReveal=mode==="reading"?glassAnswerReveal(now):0;' in THEME
    assert 'if(mode!=="reading"){' in THEME
    message_heuristic = THEME.index('var messageCount=list?list.children.length:0;')
    home_gate = THEME.rindex('if(mode!=="reading"){', 0, message_heuristic)
    assert home_gate < message_heuristic
    assert 'var scrollTravel=pageY/Math.max(520,window.innerHeight*.72);' in THEME
    assert 'noteGlassAnswerActivity()' in THEME
    assert 'mutations.some(mutationTouchesAssistant)' in THEME


def test_pointer_hover_is_binary_in_home_and_reading_modes() -> None:
    pointer = THEME.split("function updateGlassPointer(event){", 1)[1].split("function resetGlassPointer", 1)[0]
    assert 'if(glassMode()==="reading")' not in pointer
    assert 'shellApi&&shellApi.imageRect?shellApi.imageRect():null' in pointer
    assert 'glassPointerReveal=inside?1:0;' in pointer
    assert 'smoothstep(proximity)' not in pointer
    assert 'hoverRamp' not in pointer
    assert 'root.style.setProperty("--glass-pointer-x","0px");' in pointer
    assert 'root.style.setProperty("--glass-pointer-y","0px");' in pointer
    assert 'queueGlassMotion();' in pointer


def test_home_cinematic_reveal_and_variants_are_preserved() -> None:
    for token in [
        'GLASS_VARIANTS=["female","male"]',
        'var messageTravel=messageCount*.28;',
        'var travel=messageTravel+overflowTravel+scrollTravel;',
        'baseReveal=smoothstep(pingPong(travel));',
        'var restMaskStart=reading?(variant==="male"?30:34):(variant==="male"?14:18);',
        'var restMaskFull=reading?(variant==="male"?58:62):(variant==="male"?42:46);',
        'var openMaskFull=reading?(variant==="male"?20:22):(variant==="male"?8:10);',
    ]:
        assert token in THEME
    assert 'padiem-glass-female.jpg' in PORTRAIT
    assert 'padiem-glass-male.jpg' in PORTRAIT


def test_pointer_and_answer_reveal_are_composed_together_boundedly() -> None:
    assert 'var pointerReveal=glassHoverCapable()?glassPointerReveal:0;' in THEME
    assert 'var answerReveal=mode==="reading"?glassAnswerReveal(now):0;' in THEME
    assert '*(1-pointerReveal*.94)' in THEME
    assert '*(1-answerReveal*.90);' in THEME
    assert 'reveal=Math.max(0,Math.min(1,reveal));' in THEME


def test_reading_css_is_glass_only_and_reduces_visual_noise() -> None:
    assert 'data-theme="padiem-glass"' in READING
    assert 'data-glass-mode="reading"' in READING
    (grain,) = find_rules_with_selector(
        parse_rules(READING), 'html[data-theme="padiem-glass"][data-glass-mode="reading"] body::after',
    )
    assert grain.media == "not all and (min-width: 921px)"
    assert grain.declarations["--shared-six-panel-frame-grain-opacity"] == ".025"
    assert '.main-panel::before' in READING
    # #2573: desktop reading presence now follows the bounded reveal variable,
    # while retaining .28 as the calm fallback.
    assert 'opacity: var(--glass-reading-art-opacity, .28);' in READING
    assert 'root.style.setProperty("--glass-reading-art-opacity"' in THEME
    assert '.conversation' in READING
    assert 'rgba(251, 252, 253, .97)' in READING
    for other_theme in ['data-theme="light"', 'data-theme="dark"', 'data-theme="cinematic"', 'data-theme="padiem-home"']:
        assert other_theme not in READING


def test_reading_surface_overrides_legacy_chat_glass_with_explicit_state_scope() -> None:
    selector = 'html[data-theme="padiem-glass"][data-glass-mode="reading"] body .app-shell[data-state="chat"] .conversation'
    assert selector in READING
    block = READING.split(selector, 1)[1].split("}", 1)[0]
    assert 'rgba(251, 252, 253, .97)' in block
    assert 'rgba(242, 246, 248, .94)' in block
    # #8008 10차: 값만 단정한다. 중요도 캡은 계산값을 바꾸지 않는 구현 detail.
    assert 'rgba(251, 252, 253, .97)' in block
    assert 'var(--line-veil-haze)' in block
    assert '0 20px 54px rgba(28, 36, 44, .11)' in block


def test_mobile_reading_posture_is_calmer_and_overflow_is_not_hidden() -> None:
    assert '@media (max-width: 920px)' in READING
    assert '@media (max-width: 620px)' in READING
    # #2093-4: breakpoints scale proportionally (.16 / .10) and stay calmer
    # than the desktop .28 posture. Scope to each media block because the
    # reduced-motion block also carries an .08 opacity.
    tablet = READING.split('@media (max-width: 920px)', 1)[1].split('@media (max-width: 620px)', 1)[0]
    assert 'opacity: .16;' in tablet
    mobile = READING.split('@media (max-width: 620px)', 1)[1].split('@media (prefers-reduced-motion', 1)[0]
    assert 'opacity: .10;' in mobile
    assert 'overflow-x: hidden' not in READING


def test_reduced_motion_remains_authoritative_in_js_and_css() -> None:
    assert 'prefersReducedMotion()' in THEME
    assert 'window.matchMedia("(prefers-reduced-motion: reduce)")' in THEME
    # #9646: the resting branch now also covers the user background-motion
    # off choice; reduced motion remains authoritative inside the same branch.
    reduced = THEME.split('if(prefersReducedMotion()||!glassBgMotionOn()){', 1)[1].split('var now=currentGlassTime();', 1)[0]
    assert 'root.style.setProperty("--glass-art-x","0px");' in reduced
    assert 'root.style.setProperty("--glass-art-y","0px");' in reduced
    assert 'resetGlassPointer();' in reduced
    assert '@media (prefers-reduced-motion: reduce)' in READING
    assert 'transform: none !important;' in READING
    assert 'transition: none !important;' in READING


def test_glass_reading_layer_is_loaded_after_existing_glass_layers() -> None:
    base = THEME.index('ensureStylesheet("./padiem-glass.css"')
    portrait = THEME.index('ensureStylesheet("./padiem-glass-portrait.css"')
    reading = THEME.index('ensureStylesheet("./padiem-glass-reading.css"')
    assert base < portrait < reading


def test_no_new_persistence_or_product_authority() -> None:
    for forbidden in ["sessionStorage", "indexedDB", "document.cookie", "cookieStore"]:
        assert forbidden not in THEME
    # #9646: the one reviewed localStorage use is the background-motion flag.
    assert THEME.count('var GLASS_BG_MOTION_KEY = "padiem.glass.bgMotion";') == 1
    for line in THEME.splitlines():
        if "localStorage" in line:
            assert (
                "window.localStorage.getItem(GLASS_BG_MOTION_KEY)" in line
                or 'window.localStorage.setItem(GLASS_BG_MOTION_KEY,"on")' in line
                or 'window.localStorage.setItem(GLASS_BG_MOTION_KEY,"off")' in line
            ), line
    assert "/api/" not in READING
    assert "provider" not in READING.lower()
    assert "model" not in READING.lower()
