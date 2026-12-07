# -*- coding: utf-8 -*-
"""PR1 재구성: 규칙 수를 늘리지 않는 방식으로 되돌린다(래칫 대응)."""
import pathlib
def edit(path, subs):
    p = pathlib.Path(path); s = p.read_text(encoding="utf-8")
    for old, new in subs:
        assert old in s, (path, old[:70])
        assert s.count(old) == 1, (path, old[:70], s.count(old))
        s = s.replace(old, new)
    p.write_text(s, encoding="utf-8")

FRAME = "shared-six-panel-frame.css"
W_FALLBACK = ("var(--padiem-six-panel-width, "
              "min(var(--workspace-width, 1000px), calc(100% - 64px)))")
NARROW = ("min(760px, calc(100% - clamp(26px, 26px + (100vw - 640px) * 4 / 280, 30px)))")

edit(FRAME, [
("""/* #9566: 공통 틀 폭 토큰의 기본값(유리 테마가 아닌 나머지 테마). 값은 대화 판이
 * 쓰는 식과 같다(padiem-editorial.css .conversation). 유리 테마는 바로 아래
 * 유리 블록이 같은 토큰을 자기 값으로 덮어쓴다. 도구 화면(캘린더·자동화·
 * 라이브러리·유틸·회의·설정)은 자체 960px 폭 규칙 없이 이 한 토큰을 쓴다. */
body .app-shell {
  --padiem-six-panel-width: min(var(--workspace-width, 1000px), calc(100% - 64px));
}

html[data-theme="padiem-glass"] body .app-shell {""",
"""html[data-theme="padiem-glass"] body .app-shell {"""),
("""@media (min-width: 921px) {
  /* #9566: 도구 화면 작업판은 이 한 규칙의 폭을 쓴다. 유리 테마는 아래 유리
   * 규칙(같은 요소, 더 강한 선택자)이 폭과 왼쪽 여백을 이어받는다. */
  body .app-shell :is(
    .calendar-view, .connectors-view, .library-view,
    .automation-view, .meeting-view, .util-view, .settings-advanced-view
  ) {
    box-sizing: border-box;
    width: var(--padiem-six-panel-width);
    min-width: 0;
    margin: 0 auto;
  }
  html[data-theme="padiem-glass"] body .app-shell :is(""",
"""@media (min-width: 921px) {
  html[data-theme="padiem-glass"] body .app-shell :is("""),
("""/* #9566: 좁은 창에서도 도구 화면 작업판은 대화 판과 같은 폭 식을 쓴다
 * (padiem-rich.css의 대화 판 좁은 창 규칙과 같은 값). 캘린더의 유리 좁은
 * 창 규칙은 calendar.css 안에서 같은 값으로 맞춘다. */
@media (max-width: 920px) {
  body .app-shell :is(
    .calendar-view, .connectors-view, .library-view,
    .automation-view, .meeting-view, .util-view, .settings-advanced-view
  ) {
    width: min(760px, calc(100% - 30px));
    margin: 0 auto;
  }
}
@media (max-width: 640px) {
  body .app-shell :is(
    .calendar-view, .connectors-view, .library-view,
    .automation-view, .meeting-view, .util-view, .settings-advanced-view
  ) {
    width: calc(100% - 26px);
  }
}

/* The first screen is one surface.""",
"""/* #9566: 좁은 창(920px 이하)에서도 도구 화면 작업판은 대화 판과 같은 폭을
 * 쓴다. 대화 판의 두 단계 값(padiem-rich.css: 640px 이하 100%-26px, 그 위
 * 100%-30px)을 clamp 한 줄로 잇는다(640px·920px에서 정확히 만남). 캘린더의
 * 유리 좁은 창 규칙은 calendar.css 안에서 같은 값(26px)으로 맞춘다. */
@media (max-width: 920px) {
  body .app-shell :is(
    .calendar-view, .connectors-view, .library-view,
    .automation-view, .meeting-view, .util-view, .settings-advanced-view
  ) {
    width: """ + NARROW + """;
  }
}

/* The first screen is one surface."""),
("""@media (max-width: 920px) {
  /* Native responsive sizing is preserved; only scrollbar/icon fixes apply. */
  html body .app-shell .sidebar { scrollbar-gutter: stable; }
}


""",
"""/* #9566 정리: 920px 이하 사이드바 scrollbar-gutter 규칙은 위 기본 규칙과
   같은 선언의 되풀이여서 지웠다(계산값 변화 없음 — test_glass_home_visual_
   continuity_261015의 문자 고정은 기본 규칙으로 계속 충족). */


"""),
])

edit("calendar.css", [
("  gap: 14px;\n  padding: 28px clamp(18px, 4vw, 44px) 40px;\n  margin: 0 auto;\n  width: 100%;",
 "  gap: 14px;\n  padding: 28px clamp(18px, 4vw, 44px) 40px;\n  margin: 0 auto;\n  /* #9566: 자체 960px 폭 규칙을 지우고 공통 틀 폭 토큰을 읽는다(유리가 아닌\n     테마의 기본값은 대화 판과 같은 식). 좁은 창 값은 shared-six-panel-frame.css\n     의 좁은 창 규칙이 이긴다. */\n  width: " + W_FALLBACK + ";"),
("   margin: 10px auto 26px;\n   width: calc(100% - 26px);",
 "   margin: 10px auto 26px;\n   /* #9566: 대화 판의 640px 이하 값(100% - 26px)과 맞춘다(24px→26px). */\n   width: calc(100% - 26px);"),
])
edit("library.css", [
("  width: 100%;\n  margin: 0 auto;",
 "  /* #9566: 자체 960px 폭 규칙을 지우고 공통 틀 폭 토큰을 읽는다. */\n  width: " + W_FALLBACK + ";\n  margin: 0 auto;"),
])
edit("util-menu.css", [
(".util-view { display: none; padding: 28px clamp(18px, 4vw, 44px) 40px; margin: 0 auto; width: 100%; box-sizing: border-box; }",
 ".util-view { display: none; padding: 28px clamp(18px, 4vw, 44px) 40px; margin: 0 auto; /* #9566: 자체 960px 폭 규칙을 지우고 공통 틀 폭 토큰을 읽는다. */ width: " + W_FALLBACK + "; box-sizing: border-box; }"),
])
edit("standalone-views.css", [
("  padding: 28px clamp(18px, 4vw, 44px) 40px;\n  margin: 0 auto;\n  width: 100%;",
 "  padding: 28px clamp(18px, 4vw, 44px) 40px;\n  margin: 0 auto;\n  /* #9566: 자체 960px 폭 규칙을 지우고 공통 틀 폭 토큰을 읽는다. */\n  width: " + W_FALLBACK + ";"),
])
print("ok")
