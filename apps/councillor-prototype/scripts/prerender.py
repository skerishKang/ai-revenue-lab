"""Build-time prerender and thumbnail helpers for the councillor site.

The source keeps the .html containers empty so the plain local preview still runs
the client-side renderer. The dist build injects the same content as static HTML
so the first paint has the final height (CLS) and no-JS visitors still see the
records. Activity rows are enhanced in place; other renderers keep their existing behavior.
"""
from __future__ import annotations

from html import escape
from pathlib import Path
from urllib.parse import urlsplit

APP_ROOT = Path(__file__).resolve().parents[1]


def _e(value) -> str:
    return escape("" if value is None else str(value), quote=True)


def _href(url) -> str:
    value = str(url or "")
    return value if value.startswith(("http://", "https://", "./")) else ""


def _body_paragraphs(value) -> list[str]:
    return [part.strip() for part in str(value or "").split("\n\n") if part.strip()]


def _media_source_label(item) -> str:
    explicit = str(item.get("source_label") or "").strip()
    if explicit:
        return explicit
    url = str(item.get("url") or "")
    if item.get("kind") == "포토" and "PID=014" in url and "bbsSn=" not in url:
        return "의회 사진자료실 보기"
    return "의회 원문 보기"


def _link(url, class_name: str, label: str, external: bool = False) -> str:
    href = _href(url)
    if href:
        attrs = f'href="{_e(href)}"'
        if external:
            attrs += ' target="_blank" rel="noopener"'
        return f'<a class="{class_name}" {attrs}>{label}</a>'
    return f'<span class="{class_name} {class_name}-static">{label}</span>'


def _thumb_srcset(path) -> str:
    raw = str(path or "").split("?")[0]
    name = Path(raw).stem
    if not name:
        return ""
    return f"./static/images/thumbs/{name}-320.webp 320w, ./static/images/thumbs/{name}-640.webp 640w"


def _img(path, cls: str, sizes: str, width: int, height: int, alt: str = "", lazy: bool = True) -> str:
    loading = ' loading="lazy"' if lazy else ''
    return (
        f'<img class="{cls}" src="{_e(path)}" srcset="{_e(_thumb_srcset(path))}" '
        f'sizes="{sizes}" width="{width}" height="{height}" alt="{_e(alt)}"{loading}>'
    )


def _media_kind(item: dict) -> str:
    return "사진" if item["kind"] == "포토" else _e(item["kind"])


def _media_card(item, cls, content):
    url = _href(item.get("url"))
    attrs = f' data-media-thumb="{_e(item["thumb"])}" data-media-title="{_e(item["title"])}" data-media-url="{_e(url)}" data-media-kind="{_e(item.get("kind", ""))}"'
    if url:
        card = f'<a class="{cls}"{attrs} href="{_e(url)}" target="_blank" rel="noopener">{content}</a>'
        label = _media_source_label(item)
        source = f'<a class="media-source" href="{_e(url)}" target="_blank" rel="noopener" aria-label="{_e(item["title"] + " " + label + " (새 탭)")}">↗</a>'
    else:
        card = f'<span class="{cls}"{attrs}>{content}</span>'
        source = ""
    return card + source


def activity_legend(data):
    return "".join(f'<span><b>{_e(term)}</b> {_e(text)}</span>'
                   for term, text in data["activity"].get("glossary", {}).get("categories", {}).items())


def activity_terms(data, item):
    text = item["title"] + " " + item.get("body", "")
    terms = data["activity"].get("glossary", {}).get("terms", {})
    return "".join(f'<p><b>{_e(term)}</b> — {_e(meaning)}</p>'
                   for term, meaning in terms.items() if term in text)


def prerender_home(data: dict) -> dict:
    activities = data["activity"]["items"][:3]
    cards = []
    for item in activities:
        media = (
            f'<div class="ka-media">{_img(item.get("thumb"), "ka-thumb", "(max-width: 760px) 40vw, 180px", 600, 210)}'
            f'<span class="ka-badge" aria-hidden="true">◆</span></div>'
            if item.get("thumb")
            else ""
        )
        cards.append(
            f'<a class="key-activity-card" href="./activity#{_e(item["id"])}">'
            f'{media}'
            f'<div class="ka-body"><span class="ka-date">{_e(item["date"])} · {_e(item["tag"])}</span>'
            f'<p class="ka-title">{_e(item["title"])}</p>'
            f'<p class="ka-desc">{_e(item.get("body", ""))}</p></div></a>'
        )
    summary = (
        '<a class="key-activity-card is-summary" href="./activity"><div class="ka-body">'
        '<span class="ka-date">전체 기록</span>'
        '<p class="ka-desc">의회 공개 자료로 확인한 의정활동 기록입니다.</p>'
        '<span class="ka-foot">전체 의정활동 보기 →</span></div></a>'
    )
    media = [m for m in data["media"]["tiles"] if m.get("thumb")][1:4]
    media_html = "".join(
        '<li class="home-media-card">'
        + _media_card(
            m,
            "col-item",
            f'{_img(m["thumb"], "col-thumb", "120px", 120, 90)}'
            f'<div><p class="col-item-title">{_e(m["title"])}</p> '
            f'<p class="col-item-meta">{_media_kind(m)}</p></div>',
        )
        + "</li>"
        for m in media
    )
    # #8806 D9: 안쪽 쪽은 표시 없이, 바깥 사이트만 글자 뒤에 ↗.
    links = [
        ("정책자료", "./policy"),
        ("의원 소개", "./about"),
        ("의정활동", "./activity"),
        ("미디어", "./media"),
        ("의회 공식 페이지", "https://council.jeonnam-gwangju.go.kr/jngjassem/contents/lawmakerList"),
        ("중앙선거관리위원회", "http://data.nec.go.kr/resource/Cnddt_100157517520260603"),
    ]
    links_html = "".join(
        _link(
            href,
            "col-tile",
            f'<span class="col-tile-label">{_e(label)}</span>'
            + (' <span class="ext-mark" aria-hidden="true">↗</span>' if href.startswith("http") else ""),
            external=href.startswith("http"),
        )
        for label, href in links
    )
    return {"keyActivities": "".join(cards) + summary, "homeMedia": media_html, "homeLinks": links_html}


def _policy_cards(items, label: str) -> str:
    cards = []
    for index, item in enumerate(items, 1):
        meta = " · ".join(str(x) for x in (item.get("date"), item.get("note")) if x)
        cards.append(
            f'<article class="info-card"><div class="card-num">{index:02d}</div>'
            f'<h3>{_e(item["title"])}</h3>'
            + (f'<p class="policy-meta">{_e(meta)}</p>' if meta else "")
            + (f'<p>{_e(item["summary"])}</p>' if item.get("summary") else "")
            + _link(item.get("url"), "card-link", label, external=True)
            + "</article>"
        )
    return "".join(cards)


def _activity_source(url: str) -> str:
    host = urlsplit(url).hostname
    if host in ("council.jeonnam-gwangju.go.kr", "council.gwangju.go.kr"):
        return "의회 원문 보기"
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"):
        return "영상 보기"
    return "원문 보기"


def prerender_activity(data: dict) -> str:
    rows = []
    for index, item in enumerate(data["activity"]["items"], 1):
        activity_id = item.get("id") or f'a-{item.get("date") or "unknown"}-{index:02d}'
        # Keep the existing interactive row geometry. The summary and safe
        # source link are also readable when JavaScript is unavailable.
        paragraphs = _body_paragraphs(item.get("body", ""))
        source = _activity_source(_href(item.get("url")) or "")
        body_html = '<div class="detail-body">' + "".join(
            f"<p>{_e(paragraph)}</p>" for paragraph in paragraphs
        ) + "</div>" if paragraphs else ""
        rows.append(
            f'<li class="activity-item" id="{_e(activity_id)}">'
            f'<a class="activity-link" href="#{_e(activity_id)}" data-source-label="{source}">'
            f'<div class="item-date">{_e(item["date"])}'
            f'<span class="item-tag">{_e(item["tag"])}</span></div>'
            f'<div class="item-title">{_e(item["title"])}'
            '<span class="item-more" aria-hidden="true">자세히 ›</span></div></a>'
            '<noscript>'
            + body_html
            + (f'<div class="activity-terms">{activity_terms(data, item)}</div>' if activity_terms(data, item) else "")
            + (_link(item.get("url"), "detail-link", source, external=True)
               if _href(item.get("url")) else "")
            + '</noscript></li>'
        )
    return "".join(rows)


def prerender_media(data: dict) -> str:
    tiles = [m for m in data["media"]["tiles"] if m.get("thumb")]
    sizes = "(max-width: 600px) 100vw, (max-width: 1100px) 50vw, 33vw"
    cards = []
    for index, m in enumerate(tiles):
        notes = " ".join(f"<li>{_e(note)}</li>" for note in (m.get("notes") or []))
        cards.append(
            '<div class="media-card">' + _media_card(
                m,
                "media-tile",
                f'{_img(m["thumb"], "tile-thumb", sizes, 640, 480, m.get("title", ""), lazy=index >= 3)}'
                f'<div class="tile-kind">{_media_kind(m)}</div> '
                f'<div class="tile-title">{_e(m["title"])}</div> '
                f'<ul class="tile-notes">{notes}</ul>',
            ) + '</div>'
        )
    return "".join(cards)


def prerender_media_more(data: dict) -> str:
    """The link-only media tiles keep their compact list without client rendering."""
    rows = []
    for item in data["media"]["tiles"]:
        if item.get("thumb"):
            continue
        href = _href(item.get("url")) or "#"
        rows.append(
            f'<li><a href="{_e(href)}" target="_blank" rel="noopener">'
            f'<span class="link-title">{_e(item["title"])}</span>'
            f'<span class="link-kind">{_e(item.get("kind", ""))}</span></a></li>'
        )
    return "".join(rows)


def prerender_policy(data: dict) -> dict:
    policy = data["policy"]
    bills = policy["bills"]
    assemblies = sorted({int(item["assembly"]) for item in bills}, reverse=True)
    groups = []
    for assembly in assemblies:
        rows = [item for item in bills if int(item["assembly"]) == assembly]
        row_html = "".join(
            '<li class="bill-row">'
            + _link(
                item["url"],
                "bill-row-link",
                f'<span class="bill-number">{_e(item["number"])}</span> '
                f'<span class="bill-title">{_e(item["title"])}</span> '
                f'<span class="bill-date">{_e(item["date"])}</span> '
                f'<span class="bill-result">{_e(item["result"])}</span>',
                external=True,
            )
            + "</li>"
            for item in rows
        )
        label = f'제{assembly}대 광주광역시의회<span class="bill-count">{len(rows)}건</span>'
        if assembly == 8:
            groups.append(
                f'<details class="bill-group" data-assembly="{assembly}" data-total="{len(rows)}"><summary class="bill-group-title" id="bills-{assembly}" aria-expanded="false">'
                f'{label}<span class="bill-toggle-indicator" aria-hidden="true">▾</span></summary><ul class="bill-list">{row_html}</ul></details>'
            )
        else:
            groups.append(
                f'<section class="bill-group" data-assembly="{assembly}" data-total="{len(rows)}" aria-labelledby="bills-{assembly}">'
                f'<h3 class="bill-group-title" id="bills-{assembly}">{label}</h3>'
                f'<ul class="bill-list">{row_html}</ul></section>'
            )
    forums = sorted(policy["forums"], key=lambda item: item["date"], reverse=True)
    return {
        "policyForums": _policy_cards(forums, "의회 원문 보기"),
        "policyVideos": _policy_cards(policy["videos"], "영상 보기"),
        "policyBills": "".join(groups),
        "policyBillTerms": "".join(
            f'<p><b>{_e(term)}</b> — {_e(meaning)}</p>'
            for term, meaning in policy.get("glossary", {}).get("terms", {}).items()
        ),
    }


def make_thumbs(data: dict, out_dir: Path) -> int:
    try:
        from PIL import Image
    except Exception:
        print("thumbnails: skipped (Pillow is not installed)")
        return 0
    thumbs = out_dir / "static" / "images" / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    paths = [item.get("thumb") for item in data["activity"]["items"] if item.get("thumb")]
    paths += [tile.get("thumb") for tile in data["media"]["tiles"] if tile.get("thumb")]
    count = 0
    for rel in paths:
        src = APP_ROOT / rel[2:] if str(rel).startswith("./") else APP_ROOT / str(rel)
        if not src.is_file():
            continue
        try:
            with Image.open(src) as image:
                image = image.convert("RGB")
                for size in (320, 640):
                    thumb = image.copy()
                    thumb.thumbnail((size, size))
                    thumb.save(thumbs / f"{src.stem}-{size}.webp", "WEBP", quality=82)
                    count += 1
        except Exception as exc:
            print(f"thumbnail skipped {rel}: {exc}")
    return count


def prerender_news(data: dict) -> str:
    return "".join(
        '<article class="info-card site-change">'
        f'<time datetime="{_e(item["date"])}">{_e(item["date"])}</time>'
        f'<h2>{_e(item["title"])}</h2><ul>'
        + "".join(f'<li>{_e(change)}</li>' for change in item["changes"])
        + '</ul></article>'
        for item in sorted(data.get("news", []), key=lambda item: item["date"], reverse=True)
    )


def prerender_intro_video(data: dict) -> str:
    """The existing introduction video must occupy space at first paint."""
    feature = data.get("feature") or {}
    sources = feature.get("sources") or []
    if not sources:
        return ""
    src = _href(sources[0])
    if not src:
        return ""
    hero = data.get("hero") or {}
    poster = _href(hero.get("poster")) if hero.get("poster") else ""
    poster_attr = f' poster="{_e(poster)}"' if poster else ""
    result = ('<video controls preload="metadata"' + poster_attr + '>'
              + '<source src="' + _e(src) + '" type="video/mp4" />'
              + '</video>'
              + '<p class="intro-video-title">' + _e(feature.get("kind") or "소개 영상") + '</p>')
    if feature.get("title"):
        result += ('<p class="source-note">'
                   + _e(feature["title"]) + " · " + _e(hero.get("credit") or "") + '</p>')
    return result


def inject(out_dir: Path, data: dict) -> None:
    about_path = out_dir / "about.html"
    intro = prerender_intro_video(data)
    if intro and about_path.is_file():
        html = about_path.read_text(encoding="utf-8")
        slot = '<div class="intro-video" id="introVideo" hidden></div>'
        assert html.count(slot) == 1, "The introduction video slot changed"
        html = html.replace(slot, '<div class="intro-video" id="introVideo">' + intro + '</div>', 1)
        about_path.write_text(html, encoding="utf-8")
    news_path = out_dir / "news.html"
    if news_path.is_file():
        html = news_path.read_text(encoding="utf-8")
        html = html.replace('<div id="siteChangeList" class="site-change-list"></div>',
                            '<div id="siteChangeList" class="site-change-list">' + prerender_news(data) + "</div>")
        news_path.write_text(html, encoding="utf-8")
    home = prerender_home(data)
    index = out_dir / "index.html"
    if index.is_file():
        html = index.read_text(encoding="utf-8")
        html = html.replace(
            '<div class="key-activity-grid" id="keyActivities"></div>',
            f'<div class="key-activity-grid" id="keyActivities">{home["keyActivities"]}</div>',
        )
        html = html.replace(
            '<ul class="col-list" id="homeMedia"></ul>',
            f'<ul class="col-list" id="homeMedia">{home["homeMedia"]}</ul>',
        )
        html = html.replace(
            '<div class="col-tile-grid" id="homeLinks"></div>',
            f'<div class="col-tile-grid" id="homeLinks">{home["homeLinks"]}</div>',
        )
        index.write_text(html, encoding="utf-8")

    activity_path = out_dir / "activity.html"
    if activity_path.is_file():
        html = activity_path.read_text(encoding="utf-8")
        html = html.replace(
            '<ul class="activity-list" id="activityList" aria-live="polite"></ul>',
            f'<ul class="activity-list" id="activityList" aria-live="polite">{prerender_activity(data)}</ul>',
        )
        html = html.replace(
            '<p class="activity-legend" id="activityLegend" aria-label="분류 설명"></p>',
            f'<p class="activity-legend" id="activityLegend" aria-label="분류 설명">{activity_legend(data)}</p>',
        )
        count_slot = '<p class="activity-status" id="activityCount" role="status" hidden></p>'
        assert html.count(count_slot) == 1, "The activity count slot changed"
        html = html.replace(
            count_slot,
            f'<p class="activity-status" id="activityCount" role="status">{len(data["activity"]["items"])}건</p>',
        )
        activity_path.write_text(html, encoding="utf-8")

    policy = prerender_policy(data)
    policy_path = out_dir / "policy.html"
    if policy_path.is_file():
        html = policy_path.read_text(encoding="utf-8")
        html = html.replace(
            '<div class="card-grid" id="policyForums"></div>',
            f'<div class="card-grid" id="policyForums">{policy["policyForums"]}</div>',
        )
        html = html.replace(
            '<div class="card-grid" id="policyVideos"></div>',
            f'<div class="card-grid" id="policyVideos">{policy["policyVideos"]}</div>',
        )
        html = html.replace(
            '<div class="bill-groups" id="policyBills"></div>',
            f'<div class="bill-groups" id="policyBills">{policy["policyBills"]}</div>',
        )
        html = html.replace(
            '<div class="activity-terms" id="policyBillTerms" role="note" aria-label="조례안 용어 풀이"></div>',
            f'<div class="activity-terms" id="policyBillTerms" role="note" aria-label="조례안 용어 풀이">{policy["policyBillTerms"]}</div>',
        )
        policy_path.write_text(html, encoding="utf-8")

    media = prerender_media(data)
    media_path = out_dir / "media.html"
    if media_path.is_file():
        html = media_path.read_text(encoding="utf-8")
        html = html.replace(
            '<div class="media-grid" id="mediaGrid"></div>',
            f'<div class="media-grid" id="mediaGrid">{media}</div>',
        )
        html = html.replace(
            '<ul class="link-list" id="mediaMore"></ul>',
            f'<ul class="link-list" id="mediaMore">{prerender_media_more(data)}</ul>',
        )
        media_path.write_text(html, encoding="utf-8")