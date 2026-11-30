"""#7784 (part 2): the source list shows only the evidence the answer cited.

``search-sources.js`` and ``claw-answer-sources.js`` render the validated
evidence. When the answer cites ``[n]``, the visible list is that cited set
with the original numbers preserved. When it cites nothing (or its text
cannot be read), the validated set is shown whole, so a missing mark never
hides the sources.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from _support import css_display_source as sheets

ROOT = Path(__file__).resolve().parents[1]


def _run_node(script: str) -> dict:
    result = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(result.stdout.strip())


_SHIM = r'''
const fs = require("node:fs");
class El {
  constructor(tag){ this.tagName = String(tag).toUpperCase(); this.children = []; this.className = ""; this._text = ""; this.isConnected = true; this._attrs = {}; }
  get textContent(){ return this.children.length ? this.children.map((c) => c.textContent).join("") : this._text; }
  set textContent(v){ this._text = String(v ?? ""); this.children = []; }
  appendChild(c){ this.children.push(c); return c; }
  append(...ns){ ns.forEach((n) => this.appendChild(n)); }
  remove(){}
  setAttribute(k, v){ this._attrs[k] = String(v); }
  matches(sel){
    sel = String(sel).trim();
    if (sel.startsWith(".")) return String(this.className || "").split(/\s+/).includes(sel.slice(1));
    const dot = sel.indexOf(".");
    if (dot > 0){ const tag = sel.slice(0, dot).toUpperCase(); const cls = sel.slice(dot + 1); return this.tagName === tag && String(this.className || "").split(/\s+/).includes(cls); }
    return this.tagName === sel.toUpperCase();
  }
  _walk(out){ for (const c of this.children){ out.push(c); if (c.children && c.children.length) c._walk(out); } return out; }
  querySelector(sel){ return this._walk([]).find((n) => n.matches && n.matches(sel)) || null; }
  querySelectorAll(sel){ return this._walk([]).filter((n) => n.matches && n.matches(sel)); }
}
global.Element = El;
global.document = { createElement: (t) => new El(t), createTextNode: (v) => { const n = new El("#TEXT"); n._text = String(v); return n; }, documentElement: { lang: "ko" } };
global.window = {};
'''


def _visible_numbers(file_name: str, answer: str, evidence: list[dict] | None = None) -> list[str]:
    path = (ROOT / "static" / file_name).as_posix()
    if evidence is None:
        evidence = [dict(url=f"https://example.com/{i}", title=f"Source {i}", retrieved_at="2026-11-16") for i in range(1, 5)]
    script = _SHIM + f'''
const src = fs.readFileSync("{path}", "utf-8");
eval(src);
const render = (global.window.PadiemSearchSources || global.window.PadiemClawAnswerSources).render;
function makeArticle(answer) {{
  const article = new El("article"); article.className = "assistant-message";
  const content = new El("div"); content.className = "assistant-content";
  const p = new El("p"); p.textContent = answer; content.appendChild(p);
  article.appendChild(content);
  return {{ article, content }};
}}
const evidence = {json.dumps(evidence, ensure_ascii=False)};
const {{ article, content }} = makeArticle({json.dumps(answer, ensure_ascii=False)});
render(article, evidence);
const section = content.querySelector(".answer-sources");
if (!section) console.log(JSON.stringify({{ numbers: [], count: 0 }}));
else {{
  const ol = section.querySelector("ol");
  const numbers = [];
  for (const li of ol.children) {{
    const all = []; li._walk(all);
    const span = all.find((n) => n.tagName === "SPAN" && String(n.className || "").includes("answer-source-number"));
    numbers.push(span ? span.textContent : "?");
  }}
  console.log(JSON.stringify({{ numbers, count: ol.children.length }}));
}}
'''
    return _run_node(script)["numbers"]


def test_search_sources_show_only_cited_evidence() -> None:
    assert _visible_numbers("search-sources.js", "가격은 [1]에 따라 달라요. 자세한 건 [3]을 보세요.") == ["[1]", "[3]"]
    assert _visible_numbers("search-sources.js", "근거 [2] 하나만 썼어요.") == ["[2]"]


def test_search_sources_show_all_when_nothing_cited() -> None:
    # No citation mark -> show the validated set (a missing mark must never
    # hide the sources). See the search behavior fix for #7792.
    assert _visible_numbers("search-sources.js", "공지 문구입니다. 출처 없이 작성했어요.") == ["[1]", "[2]", "[3]", "[4]"]


def test_grouped_citations_keep_all_positions_for_both_surfaces() -> None:
    evidence = [
        {"url": "https://example.com/same", "title": "", "retrieved_at": "2026-11-30"},
        {"url": "https://example.com/same", "title": "Second", "retrieved_at": "2026-11-30"},
        {"url": "https://example.com/third", "title": "Third", "retrieved_at": "2026-11-30"},
    ]
    for renderer in ("search-sources.js", "claw-answer-sources.js"):
        assert _visible_numbers(renderer, "Shares [1, 2], change [3].", evidence) == ["[1]", "[2]", "[3]"]
        assert _visible_numbers(renderer, "Source [2] alone.", evidence) == ["[2]"]
        assert _visible_numbers(renderer, "No citation marks.", evidence) == ["[1]", "[2]", "[3]"]


def test_search_sources_keep_static_contract() -> None:
    js = sheets.sheet("search-sources.js")
    assert "function renderSources(article, evidence, research = null)" in js
    assert "citedSourceNumbers(answerText)" in js
    assert "cited.size" in js
    assert "citedOnly.has(entry.index + 1)" in js
    assert 'number.textContent = `[${index + 1}]`' in js
    assert "innerHTML" not in js
    assert "insertAdjacentHTML" not in js
