# -*- coding: utf-8 -*-
"""#9572 재정리 — 시험 2건을 accent 토큰 형태로(같은 뜻, 값만 변경)."""
import pathlib

p = pathlib.Path("tests/test_261109_card_accent_tokens_7187.py")
s = p.read_text(encoding="utf-8")
old = (
    '        self.assertIn(".eyebrow { color: var(--padiem-brand-text);", themes)\n'
    '        self.assertIn(".eyebrow::before { background: var(--padiem-brand-bright);", themes)'
)
new = (
    '        # #9566: 머리표 글자·점은 다섯 테마 공용 accent(남색 계열로 값 통일)를\n'
    '        # 읽는다 — 토큰 이름은 그대로 두고 값만 바꿨다.\n'
    '        self.assertIn(".eyebrow { color: var(--accent);", themes)\n'
    '        self.assertIn(".eyebrow::before { background: var(--accent);", themes)'
)
assert s.count(old) == 1, "261109 target not found"
s = s.replace(old, new)

old2 = (
    '    def test_the_token_file_defines_the_family_per_theme(self) -> None:\n'
    '        text = TOKENS.read_text(encoding="utf-8")\n'
    '        root = text[text.index(":root {"): text.index("' + chr(92) + 'n}", text.index(":root {"))]\n'
    '        self.assertIn("--accent: #6557e8;", root)\n'
    '        self.assertIn("--accent-contrast: #ffffff;", root)\n'
    '        self.assertIn("--accent-soft: #efedff;", root)\n'
    '        self.assertIn("--accent-strong: #5546d6;", root)\n'
    '        self.assertIn("--card-border: #e3e3e9;", root)\n'
    '        blocks = _theme_blocks(text)\n'
    '        self.assertEqual(set(blocks),\n'
    '                         {"light", "dark", "cinematic", "padiem-home", "padiem-glass"})\n'
    '        for theme in blocks:\n'
    '            self.assertIn(f"--accent: {ACCENT_VALUES[theme]};", blocks[theme], theme)\n'
    '            self.assertIn(f"--accent-contrast: {ACCENT_CONTRAST_VALUES[theme]};",\n'
    '                          blocks[theme], theme)\n'
    '            self.assertIn(f"--accent-soft: {ACCENT_SOFT_VALUES[theme]};",\n'
    '                          blocks[theme], theme)\n'
    '            self.assertIn(f"--accent-strong: {ACCENT_STRONG_VALUES[theme]};",\n'
    '                          blocks[theme], theme)\n'
    '            self.assertIn(f"--card-border: {CARD_BORDER_VALUES[theme]};",\n'
    '                          blocks[theme], theme)\n'
)
new2 = (
    '    def test_the_token_file_defines_the_family_per_theme(self) -> None:\n'
    '        text = TOKENS.read_text(encoding="utf-8")\n'
    '        root = text[text.index(":root {"): text.index("' + chr(92) + 'n}", text.index(":root {"))]\n'
    '        # #9566: 다섯 테마가 같이 쓰는 남색 계열 값(:root 기본값, 유리 보내기\n'
    '        # 단추 남색 계열에서 온 값). 토큰 이름은 그대로 두고 값만 바꿨다.\n'
    '        self.assertIn("--accent: #2f6f99;", root)\n'
    '        self.assertIn("--accent-contrast: #ffffff;", root)\n'
    '        self.assertIn("--accent-soft: rgba(121, 188, 231, .16);", root)\n'
    '        self.assertIn("--accent-strong: #26587e;", root)\n'
    '        self.assertIn("--card-border: #e3e3e9;", root)\n'
    '        blocks = _theme_blocks(text)\n'
    '        self.assertEqual(set(blocks),\n'
    '                         {"light", "dark", "cinematic", "padiem-home", "padiem-glass"})\n'
    '        # #9566: 밝은 바탕 테마(light·padiem-home·padiem-glass)는 :root의 통일된\n'
    '        # 값을 그대로 받으려 덮어쓰기를 지웠다.\n'
    '        for theme in ("light", "padiem-home", "padiem-glass"):\n'
    '            for token in ("--accent:", "--accent-contrast:", "--accent-soft:",\n'
    '                          "--accent-strong:"):\n'
    '                self.assertNotIn(token, blocks[theme], theme)\n'
    '        # #9566: 어두운 바탕 테마(dark·cinematic)는 채움을 공용 값으로 맞추고,\n'
    '        # 강조 글자(--accent-strong)만 밝은 톤 #79bce7로 조정해 남긴다(어두운\n'
    '        # 판 위 #2f6f99 글자가 4.5:1에 못 미쳐서다 — 기존 대비 토큰의 값 조정).\n'
    '        for theme in ("dark", "cinematic"):\n'
    '            self.assertIn("--accent: #2f6f99;", blocks[theme], theme)\n'
    '            self.assertIn("--accent-contrast: #ffffff;", blocks[theme], theme)\n'
    '            self.assertIn("--accent-soft: rgba(121, 188, 231, .16);", blocks[theme], theme)\n'
    '            self.assertIn("--accent-strong: #79bce7;", blocks[theme], theme)\n'
    '        for theme in blocks:\n'
    '            self.assertIn(f"--card-border: {CARD_BORDER_VALUES[theme]};",\n'
    '                          blocks[theme], theme)\n'
)
assert s.count(old2) == 1, "261109 family test not found"
s = s.replace(old2, new2)
p.write_text(s, encoding="utf-8")

p = pathlib.Path("tests/test_261202_themes_full_c3_7811.py")
s = p.read_text(encoding="utf-8")
old3 = '        "background": "var(--padiem-brand-bright)",'
new3 = '        "background": "var(--accent)",'
assert s.count(old3) == 1, "261202 dot not found"
s = s.replace(old3, new3)
old4 = '        "color": "var(--padiem-brand-text)",'
new4 = '        "color": "var(--accent)",'
assert s.count(old4) == 1, "261202 ink not found"
s = s.replace(old4, new4)
s = s.replace(
    "    # #9566: 머리표 점 색은 테마 --accent 대신 공통 브랜드 색 토큰을 읽는다.",
    "    # #9566: 머리표 점 색은 다섯 테마 공용 accent(남색 계열로 값 통일).")
s = s.replace(
    "    # #9566: 머리표 글자도 공통 브랜드 색 토큰(밝은 바탕 기본값 #2f6f99).",
    "    # #9566: 머리표 글자도 다섯 테마 공용 accent(남색 계열 #2f6f99).")
p.write_text(s, encoding="utf-8")
print("ok")
