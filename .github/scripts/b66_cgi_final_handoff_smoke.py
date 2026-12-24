"""B66 CGI first-delivery Production browser smoke (#3521).

Runs only when explicitly authorized. Credentials are consumed from the GitHub
Production Environment and are never printed. The browser exercises the real
standalone B66 Production UI:

1) password login + assigned CGI Saved Quote Skill readiness
2) Guided quote path (AI/model interpret calls: zero)
3) complete free-form quote (one interpret POST)
4) partial free-form + bounded follow-up (two interpret POSTs)
5) QuoteCore totals + result view + certified PDF download

No retry, provider fanout, account creation, Saved Skill mutation, or raw
response logging is permitted.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

TARGET_URL = "https://quick-quote-kr.pages.dev/"
INTERPRET_PATH = "/api/padiem/b66/quote/interpret"
PDF_PATH = "/api/padiem/b66/quote/pdf"
MAX_INTERPRET_POSTS = 3
MAX_PDF_POSTS = 3
RETRY = 0
FALLBACK = 0

COMPLETE_TEXT = "대한건설에 배관 100미터, 미터당 18000원, 부가세 별도"
PARTIAL_TEXT = "대한건설에 배관 100미터, 부가세 별도"
FOLLOWUP_TEXT = "미터당 18000원"


# #3751: interpretation errors have two independent 502 owners. Mirror the
# exact product-owned header vocabulary; .github/tests checks it against the
# canonical B66 route without importing app dependencies.
B66_INTERPRET_ERROR_CODES = frozenset({
    "quote_interpretation_failed",
    "quote_runtime_unavailable",
    "quote_model_unavailable",
    "padiem_service_unavailable",
})
B66_INTERPRET_FAILURE_STAGES = frozenset({
    "interpreter_exception",
    "projection_missing_safe_dict",
    "runtime_unavailable",
    "model_selection",
    "provider_execution",
    "provider_response",
})
B66_INTERPRET_EXCEPTION_FAMILIES = frozenset({
    "chat_runtime_non_upstream",
    "type_error",
    "value_error",
    "runtime_error",
    "unexpected_exception",
})

B66_UPSTREAM_CLASS_VOCABULARY = frozenset({
    "upstream_timeout",
    "upstream_busy",
    "upstream_response_too_large",
    "malformed_upstream",
    "upstream_malformed_json",
    "upstream_unexpected_shape",
    "upstream_missing_content",
    "upstream_non_text_content",
    "upstream_empty_answer",
    "upstream_unavailable",
    "provider_auth_error",
    "provider_route_error",
    "provider_server_error",
    "upstream_execution_failed",
    "upstream_error",
    "upstream_binding_unavailable",
})


class SmokeFailure(RuntimeError):
    pass


@dataclass
class Counters:
    interpret_posts: int = 0
    pdf_posts: int = 0
    direct_provider_requests: int = 0


def _shot(page, name: str) -> None:
    """Env-gated customer-view screenshot (default OFF: no files written)."""
    raw = os.environ.get("B66_SCREENSHOT_DIR", "").strip()
    if not raw:
        return
    out = Path(raw)
    out.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(out / name), full_page=True, animations="disabled")


def _fail(code: str) -> None:
    raise SmokeFailure(code)


def _bounded_b66_interpret_failure(
    body_text: object, headers: object
) -> tuple[str, str, str]:
    """Return only two enumerated error codes and a canonical upstream class.

    Deliberately neither returns nor logs response.body, message, customer
    content, URL, IDs, raw headers, model/provider payloads or trace text.
    Unexpected shapes, non-JSON, oversized envelopes and unrecognized header
    values are all opaque rather than a new diagnostic vocabulary.
    """
    code = "UNCLASSIFIED"
    upstream_class = "UNCLASSIFIED"
    if isinstance(body_text, str) and len(body_text) <= 8192:
        try:
            data = json.loads(body_text)
            error = data.get("error") if isinstance(data, dict) else None
            candidate = error.get("code") if isinstance(error, dict) else None
            if isinstance(candidate, str) and candidate in B66_INTERPRET_ERROR_CODES:
                code = candidate
        except (ValueError, TypeError):
            pass

    if code == "quote_interpretation_failed":
        layer = "B66_INTERPRETER_ROUTE"
        if hasattr(headers, "get"):
            candidate = headers.get("x-b66-upstream-class")
            if (
                isinstance(candidate, str)
                and candidate in B66_UPSTREAM_CLASS_VOCABULARY
            ):
                upstream_class = candidate
    elif code in {"quote_runtime_unavailable", "quote_model_unavailable"}:
        layer = "B66_INTERPRETER_ROUTE"
    elif code == "padiem_service_unavailable":
        layer = "PAGES_UPSTREAM_PROXY"
    else:
        layer = "UNCLASSIFIED"

    return code, layer, upstream_class


def _print_bounded_b66_interpret_failure(response: object) -> None:
    """Observe existing failure response; NEVER create a new provider request."""
    body_text = None
    headers = getattr(response, "headers", None)
    try:
        content_type = headers.get("content-type", "") if hasattr(headers, "get") else ""
        if isinstance(content_type, str) and "application/json" in content_type.lower():
            body_text = response.text()  # type: ignore[attr-defined]
    except Exception:
        pass
    code, layer, upstream_class = _bounded_b66_interpret_failure(body_text, headers)
    print("B66_INTERPRET_ERROR_CODE=" + code, flush=True)
    print("B66_INTERPRET_ERROR_LAYER=" + layer, flush=True)
    print("B66_INTERPRET_UPSTREAM_CLASS=" + upstream_class, flush=True)
    failure_stage = "UNCLASSIFIED"
    exception_family = "UNCLASSIFIED"
    if code in {
        "quote_interpretation_failed",
        "quote_runtime_unavailable",
        "quote_model_unavailable",
    } and hasattr(headers, "get"):
        candidate = headers.get("x-b66-interpret-failure-stage")
        if isinstance(candidate, str) and candidate in B66_INTERPRET_FAILURE_STAGES:
            failure_stage = candidate
            if candidate == "interpreter_exception" and upstream_class == "UNCLASSIFIED":
                family = headers.get("x-b66-interpret-exception-family")
                if (
                    isinstance(family, str)
                    and family in B66_INTERPRET_EXCEPTION_FAMILIES
                ):
                    exception_family = family
    print("B66_INTERPRET_FAILURE_STAGE=" + failure_stage, flush=True)
    print("B66_INTERPRET_EXCEPTION_FAMILY=" + exception_family, flush=True)


_CF_RAY_GRAMMAR = re.compile(r"^[0-9a-fA-F]{8,32}-[A-Za-z]{3,5}$")


def _bounded_latency_bucket(elapsed_seconds: object) -> str:
    """Only bounded timing categories; no free-text diagnostics or payloads."""
    if isinstance(elapsed_seconds, bool) or not isinstance(elapsed_seconds, (int, float)):
        return "UNCLASSIFIED"
    if not 0 <= elapsed_seconds < 3600:
        return "UNCLASSIFIED"
    if elapsed_seconds < 1:
        return "LT_1S"
    if elapsed_seconds < 5:
        return "1_5S"
    if elapsed_seconds < 15:
        return "5_15S"
    if elapsed_seconds < 30:
        return "15_30S"
    if elapsed_seconds < 60:
        return "30_60S"
    return "GE_60S"


def _print_bounded_interpret_timing(
    stage: str, elapsed_seconds: object, response: object
) -> None:
    """Read already delivered response once; never call a model or reveal PII.

    CF-Ray is the browser-visible Pages edge identifier only. It does NOT
    establish a direct B14 provider attempt, and the time includes UI send.
    """
    if stage not in ("complete", "partial", "followup"):
        _fail("invalid_interpret_stage")
    headers = getattr(response, "headers", None)
    raw_ray = headers.get("cf-ray") if hasattr(headers, "get") else None
    pages_ray = raw_ray if isinstance(raw_ray, str) and _CF_RAY_GRAMMAR.fullmatch(raw_ray) else "UNAVAILABLE"
    print("B66_INTERPRET_TIMING_STAGE=" + stage.upper(), flush=True)
    print("B66_INTERPRET_CLIENT_DURATION_BUCKET=" + _bounded_latency_bucket(elapsed_seconds), flush=True)
    print("B66_PAGES_CF_RAY=" + pages_ray, flush=True)


def _is_direct_provider(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    # #3566: the chat shell imports a Manrope CSS stylesheet from Google Fonts.
    # fonts.googleapis.com/css2 is a static font resource, NOT a model API.
    # The legacy suffix-only googleapis.com rule incorrectly marked every
    # normal page load as a direct AI provider call and failed the canary after
    # an HTTP 200 + visible answer. Exempt only the exact stylesheet endpoints;
    # real Google model APIs and every other googleapis path remain blocked.
    if host == "fonts.googleapis.com" and parsed.path in ("/css", "/css2"):
        return False
    return (
        host.endswith("kilo.ai")
        or host.endswith("openrouter.ai")
        or host.endswith("googleapis.com")
        or host.endswith("anthropic.com")
        or host.endswith("openai.com")
    )


def _send(page, text: str) -> None:
    page.locator("#easyComposer").fill(text)
    page.locator("#easySend").click()


def _click_chip(page, label: str) -> None:
    locator = page.locator("#easyChipRow button", has_text=label)
    try:
        locator.wait_for(state="visible", timeout=5000)
    except Exception as exc:
        raise SmokeFailure("chip_missing_" + label) from exc
    if locator.count() != 1:
        _fail("chip_not_unique_" + label)
    locator.click()


def _click_chip_index(page, *, index: int, expected_count: int, stage: str) -> None:
    try:
        page.wait_for_function(
            "([selector, expected]) => document.querySelectorAll(selector).length === expected",
            arg=["#easyChipRow button", expected_count],
            timeout=5000,
        )
    except Exception as exc:
        raise SmokeFailure("guided_chip_count_" + stage) from exc
    try:
        page.locator("#easyChipRow button").nth(index).click(timeout=5000)
    except Exception as exc:
        raise SmokeFailure("guided_chip_click_" + stage) from exc


def _wait_runtime_ready(page) -> None:
    page.wait_for_function(
        """() => {
          const b = window.B66QuoteRuntimeBridge;
          if (!b || typeof b.readiness !== 'function') return false;
          const r = b.readiness();
          return Boolean(r && r.ready === true);
        }""",
        timeout=30000,
    )


def _draft(page):
    return page.evaluate("() => window.B66QuoteAppBridge.getDraft()")


def _totals(page):
    return page.evaluate(
        """() => {
          const d = window.B66QuoteAppBridge.getDraft();
          return window.QuoteCore.computeDraftTotals(d);
        }"""
    )


def _assert_quote(
    page,
    *,
    recipient: str,
    item: str,
    qty: float,
    unit_price: float,
    grand: float,
) -> dict:
    draft = _draft(page)
    if not isinstance(draft, dict):
        _fail("draft_missing")
    if (draft.get("recipient") or {}).get("company") != recipient:
        _fail("recipient_mismatch")
    items = draft.get("items")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        _fail("items_shape_mismatch")
    row = items[0]
    if row.get("name") != item:
        _fail("item_name_mismatch")
    if row.get("qty") != qty:
        _fail("item_qty_mismatch")
    if row.get("unitPrice") != unit_price:
        _fail("item_price_mismatch")
    if (draft.get("tax") or {}).get("mode") != "EXCLUSIVE":
        _fail("tax_mode_mismatch")

    totals = _totals(page)
    if not isinstance(totals, dict) or totals.get("grand") != grand:
        _fail("quote_core_grand_mismatch")
    return draft


def _pdf_download_probe(page, counters: Counters) -> None:
    print("SMOKE_STAGE=PDF_PROBE_START", flush=True)
    # CGI client-raster mode is the only accepted current customer download.
    # Previously this smoke REQUIRED 3 backend PDF POSTs; now it MUST see ZERO.
    # No fallback to the 503 Cloudflare renderer or deferred Modal.
    if not page.evaluate("""() => {
        const selected = document.getElementById('padiemSavedSkillSelect');
        const exporter = window.B66BrowserPdf;
        const readiness = window.B66QuoteRuntimeBridge?.readiness?.();
        return Boolean(selected && exporter && exporter.isCgiSkill(selected.value) &&
            readiness?.ready === true);
    }"""):
        _fail("cgi_browser_pdf_not_active")
    print("SMOKE_STAGE=PDF_PREVIEW_IMAGE_WAIT", flush=True)
    try:
        page.wait_for_function("""() => {
            const image = document.getElementById('cgiCertifiedPreviewBase');
            return image && image.complete && image.naturalWidth === 1190 &&
                image.naturalHeight === 1682;
        }""", timeout=15000)
    except Exception as exc:
        # Bounded booleans only: never print user data, URLs, cookies, tokens or responses.
        flags = page.evaluate("""() => {
            const im = document.getElementById('cgiCertifiedPreviewBase');
            const preview = document.getElementById('cgiCertifiedPreview');
            return {
                element: !!im,
                src: !!im?.getAttribute('src'),
                loaded: !!im?.complete,
                width: im?.naturalWidth === 1190,
                height: im?.naturalHeight === 1682,
                shown: !!preview && preview.hidden === false,
                paper: !!document.getElementById('quotePaper'),
                cgiHost: !!document.getElementById('cgiV2Content'),
                cgiLayout: document.getElementById('quotePaper')?.dataset.layoutVariant === 'cgi-v2',
                skillSelect: !!document.getElementById('padiemSavedSkillSelect')?.value,
                ownerSkill: window.B66BrowserPdf?.isCgiSkill?.(
                    document.getElementById('padiemSavedSkillSelect')?.value) === true,
                serverMatch: window.B66QuoteSkillBridge?.serverSkillId?.() ===
                    document.getElementById('padiemSavedSkillSelect')?.value,
                activeMatch: window.B66QuoteSkillBridge?.activeSkillId?.() ===
                    document.getElementById('padiemSavedSkillSelect')?.value,
                scriptLoaded: !!window.B66BrowserPdf
            };
        }""")
        if not isinstance(flags, dict):
            raise SmokeFailure("cgi_preview_image_unavailable") from exc
        status = "_".join(
            name + str(int(flags.get(name) is True))
            for name in (
                "element", "src", "loaded", "width", "height", "shown",
                "paper", "cgiHost", "cgiLayout", "skillSelect", "ownerSkill",
                "serverMatch", "activeMatch", "scriptLoaded"
            )
        )
        raise SmokeFailure("cgi_preview_image_" + status) from exc
    print("SMOKE_STAGE=PDF_PREVIEW_IMAGE_READY", flush=True)
    before = counters.pdf_posts
    if before != 0:
        _fail("unexpected_server_pdf_post")
    try:
        with page.expect_download(timeout=30000) as download_info:
            page.locator("#printPdf").click()
        download = download_info.value
        print("SMOKE_STAGE=PDF_DOWNLOAD_EVENT", flush=True)
    except Exception as exc:
        raise SmokeFailure("browser_pdf_download_missing") from exc
    if counters.pdf_posts != before:
        _fail("cgi_browser_pdf_used_server")
    if not str(download.suggested_filename or "").lower().endswith(".pdf"):
        _fail("pdf_filename_invalid")
    raw_dir = os.environ.get("B66_SCREENSHOT_DIR", "").strip()
    if raw_dir:
        out = Path(raw_dir)
        out.mkdir(parents=True, exist_ok=True)
        download.save_as(str(out / "07_downloaded_quote.pdf"))
    # Reading the downloaded artifact is bounded; raw bytes never printed.
    body = Path(download.path()).read_bytes()
    if not isinstance(body, bytes) or not body.startswith(b"%PDF-"):
        _fail("browser_pdf_bytes_invalid")
    if not (100_000 <= len(body) <= 4_000_000):
        _fail("browser_pdf_bytes_bounds")
    if b"/MediaBox [0 0 595 841]" not in body or b"/DCTDecode" not in body:
        _fail("browser_pdf_a4_image_contract_missing")


def _open_result_and_download(page, counters: Counters) -> None:
    print("SMOKE_STAGE=RESULT_OPEN", flush=True)
    _click_chip(page, "견적서 확인하기")
    page.locator("#directView").wait_for(state="visible", timeout=10000)
    _shot(page, "05_quote_preview.png")
    _pdf_download_probe(page, counters)
    _shot(page, "06_pdf_download_complete.png")


def _reset_browser_local_quote_state(page) -> None:
    page.evaluate(
        """() => {
          if (window.B66QuoteRuntimeBridge && typeof window.B66QuoteRuntimeBridge.clearPending === 'function') {
            window.B66QuoteRuntimeBridge.clearPending();
          }
          localStorage.clear();
        }"""
    )
    page.reload(wait_until="domcontentloaded", timeout=30000)
    _wait_runtime_ready(page)


def _login(page, username: str, password: str) -> None:
    print("SMOKE_STAGE=PAGE_GOTO")
    page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
    _shot(page, "01_logged_out_home.png")
    print("SMOKE_STAGE=ACCOUNT_BUTTON")
    page.locator("#padiemAccountButton").click()
    print("SMOKE_STAGE=LOGIN_FORM")
    page.locator("#padiemLoginForm").wait_for(state="visible", timeout=15000)
    _shot(page, "02_login_form_empty.png")
    page.locator("#padiemLoginIdentifier").fill(username)
    page.locator("#padiemLoginPassword").fill(password)
    try:
        with page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and urlparse(response.url).path == "/api/padiem/auth/password/login"
            ),
            timeout=15000,
        ) as login_info:
            page.locator("#padiemLoginSubmit").click()
        login_response = login_info.value
    except Exception as exc:
        raise SmokeFailure("login_response_missing") from exc
    if login_response.status != 200:
        _fail("login_http_" + str(login_response.status))

    print("SMOKE_STAGE=LOGIN_HTTP_200")
    # The canonical three-pane shell intentionally hides the legacy account panel
    # after moving account/skill controls into the left rail. Runtime readiness,
    # not legacy-panel visibility, is the authenticated product authority.
    try:
        _wait_runtime_ready(page)
    except Exception as exc:
        readiness = page.evaluate(
            """() => {
              const b = window.B66QuoteRuntimeBridge;
              return b && typeof b.readiness === 'function' ? b.readiness() : null;
            }"""
        )
        if not isinstance(readiness, dict):
            raise SmokeFailure("runtime_bridge_missing") from exc
        code = "runtime_not_ready_a%s_s%s_p%s" % (
            int(readiness.get("authenticated") is True),
            int(readiness.get("skillReady") is True),
            int(readiness.get("profileReady") is True),
        )
        raise SmokeFailure(code) from exc

    print("SMOKE_STAGE=RUNTIME_READY")
    skill_count = page.locator("#padiemSavedSkillSelect option").count()
    if skill_count != 1:
        _fail("saved_skill_count_not_one")
    _shot(page, "03_logged_in_cgi_skill.png")
    print("SMOKE_STAGE=LOGIN_READY")


def _require_b14_completion(response, stage: str) -> None:
    """HTTP 200 is not sufficient: deterministic rescue is not model E2E."""
    if response.headers.get("x-b66-result-origin") != "registered_model_completion":
        _fail(stage + "_not_registered_model_completion")


_B66_EXACT_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")


def _select_customer_quote_model(page, selected_model_id: str) -> None:
    """Explicitly select ONE operator-authorized, served B14 model.

    Never invent a default or infer readiness from local/source B14 registry.
    No network interpret call occurs until the currently served customer
    dropdown contains this exact selected ID and is enabled.
    """
    if (
        not isinstance(selected_model_id, str)
        or not _B66_EXACT_MODEL_RE.fullmatch(selected_model_id)
        or selected_model_id.startswith("padiem-profile/")
    ):
        _fail("explicit_quote_model_required")
    try:
        selector = page.locator("#padiemQuoteModelSelect")
        page.wait_for_function(
            """(expected) => {
              const select = document.querySelector('#padiemQuoteModelSelect');
              return !!select && !select.disabled &&
                Array.from(select.options).some(option => option.value === expected);
            }""",
            arg=selected_model_id,
            timeout=15000,
        )
        selector.select_option(value=selected_model_id)
        if selector.input_value() != selected_model_id:
            _fail("quote_model_selection_mismatch")
    except SmokeFailure:
        raise
    except Exception as exc:
        raise SmokeFailure("selected_quote_model_not_ready") from exc
    print("B66_EXPLICIT_MODEL_SELECTED=PASS")
    print("B66_MODEL_AUTO_SELECTION=0")


def _require_empty_guided_slot(page) -> None:
    """Fail closed if CGI alpha already owns an unfinished guided quotation.

    Never auto-confirm an overwrite or clear unknown server-owned customer state.
    Returning only bounded booleans/status keeps quote data out of CI logs.
    """
    try:
        result = page.evaluate(
            """async () => {
              const r=await fetch('/api/padiem/b66/guided-draft',{
                method:'GET',credentials:'same-origin',cache:'no-store'
              });
              const j=await r.json().catch(()=>null);
              return {status:r.status,valid:j?.ok===true,
                      empty:j?.ok===true&&j.state===null};
            }"""
        )
        if (not isinstance(result, dict) or result.get("status") != 200
                or result.get("valid") is not True):
            _fail("guided_slot_preflight_unavailable")
        if result.get("empty") is not True:
            _fail("guided_slot_preexisting_no_mutation")
    except SmokeFailure:
        raise
    except Exception as exc:
        raise SmokeFailure("guided_slot_preflight_failed") from exc
    print("GUIDED_ACCOUNT_SLOT_EMPTY=PASS", flush=True)


def _require_guided_input_ready(page) -> None:
    """Wait for startGuidedIfReady's async D1 check to finish before first fill."""
    try:
        page.wait_for_function(
            """() => {
              const input=document.getElementById('easyComposer');
              const send=document.getElementById('easySend');
              const view=window.history.state?.b66View;
              return view==='guided' && !!input && !!send &&
                !input.disabled && !send.disabled &&
                input.getClientRects().length>0;
            }""",
            timeout=12000,
        )
    except Exception as exc:
        raise SmokeFailure("guided_first_question_not_ready") from exc
    print("GUIDED_FIRST_INPUT_READY=PASS", flush=True)


def _guided(page, counters: Counters) -> None:
    before = counters.interpret_posts
    print("SMOKE_STAGE=GUIDED_START", flush=True)
    try:
        page.locator("#guidedStarter").click(timeout=8000)
    except Exception as exc:
        raise SmokeFailure("guided_start_button_not_actionable") from exc
    _require_guided_input_ready(page)

    _send(page, "\uac00\uc774\ub4dc\ud14c\uc2a4\ud2b8\uac74\uc124")
    _click_chip_index(page, index=0, expected_count=1, stage="recipient_person_none")
    _send(page, "\ubc30\uad00")
    _click_chip_index(page, index=1, expected_count=4, stage="quantity_two")
    _send(page, "10000")
    _click_chip_index(page, index=1, expected_count=2, stage="items_done")
    _click_chip_index(page, index=0, expected_count=4, stage="tax_exclusive")
    _click_chip_index(page, index=0, expected_count=1, stage="memo_none")
    _click_chip_index(page, index=0, expected_count=1, stage="sender_current")
    _click_chip_index(page, index=0, expected_count=3, stage="finish")
    page.wait_for_function(
        """() => {
          const d = window.B66QuoteAppBridge.getDraft();
          return d && d.recipient && d.recipient.company === '가이드테스트건설'
            && Array.isArray(d.items) && d.items.length === 1
            && d.items[0].name === '배관'
            && d.items[0].qty === 2
            && d.items[0].unitPrice === 10000;
        }""",
        timeout=10000,
    )

    _assert_quote(
        page,
        recipient="가이드테스트건설",
        item="배관",
        qty=2,
        unit_price=10000,
        grand=22000,
    )
    if counters.interpret_posts != before:
        _fail("guided_used_interpret")
    _shot(page, "04_quote_ready_in_chat.png")
    print("SMOKE_STAGE=GUIDED_VALIDATED_BEFORE_PDF", flush=True)
    _open_result_and_download(page, counters)
    print("GUIDED=PASS")
    print("GUIDED_INTERPRET_POSTS=0")
    print("GUIDED_QUOTECORE_TOTAL=PASS")
    print("GUIDED_PDF_DOWNLOAD=PASS")
    print("GUIDED_PRINT_OR_PDF=PASS")


def _complete_free_form(page, counters: Counters, selected_model_id: str) -> None:
    _reset_browser_local_quote_state(page)
    _select_customer_quote_model(page, selected_model_id)
    page.locator("#freeChatStarter").click()

    before = counters.interpret_posts
    started_interpret = time.monotonic()
    with page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlparse(response.url).path == INTERPRET_PATH
        ),
        timeout=60000,
    ) as info:
        _send(page, COMPLETE_TEXT)
    response = info.value
    _print_bounded_interpret_timing("complete", time.monotonic() - started_interpret, response)
    if response.status != 200:
        _print_bounded_b66_interpret_failure(response)
        _fail("complete_interpret_http_" + str(response.status))
    _require_b14_completion(response, "complete")

    page.wait_for_function(
        """() => {
          const d = window.B66QuoteAppBridge.getDraft();
          return d && d.recipient && d.recipient.company === '대한건설'
            && Array.isArray(d.items) && d.items.length === 1
            && d.items[0].name === '배관'
            && d.items[0].qty === 100
            && d.items[0].unitPrice === 18000;
        }""",
        timeout=15000,
    )
    _assert_quote(
        page,
        recipient="대한건설",
        item="배관",
        qty=100,
        unit_price=18000,
        grand=1980000,
    )
    if counters.interpret_posts != before + 1:
        _fail("complete_interpret_budget_mismatch")
    _open_result_and_download(page, counters)
    print("COMPLETE_FREEFORM=PASS")
    print("COMPLETE_QUOTECORE_TOTAL=1980000")
    print("COMPLETE_PDF_DOWNLOAD=PASS")
    print("COMPLETE_PRINT_OR_PDF=PASS")


def _partial_followup(page, counters: Counters, selected_model_id: str) -> None:
    _reset_browser_local_quote_state(page)
    _select_customer_quote_model(page, selected_model_id)
    page.locator("#freeChatStarter").click()

    before = counters.interpret_posts
    started_interpret = time.monotonic()
    with page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlparse(response.url).path == INTERPRET_PATH
        ),
        timeout=60000,
    ) as info:
        _send(page, PARTIAL_TEXT)
    first = info.value
    _print_bounded_interpret_timing("partial", time.monotonic() - started_interpret, first)
    if first.status != 200:
        _print_bounded_b66_interpret_failure(first)
        _fail("partial_interpret_http_" + str(first.status))
    _require_b14_completion(first, "partial")

    page.wait_for_function(
        """() => {
          const text = document.getElementById('easyMessageList')?.innerText || '';
          return text.includes('단가는 얼마인가요?');
        }""",
        timeout=10000,
    )
    pending = page.evaluate("() => window.B66QuoteRuntimeBridge.pendingQuote()")
    if not isinstance(pending, dict):
        _fail("pending_quote_missing")
    if pending.get("turns") != 1:
        _fail("pending_turn_count_mismatch")
    if pending.get("missing") != ["unitPrice"]:
        _fail("pending_missing_mismatch")
    pending_quote_no = pending.get("quoteNo")
    pending_issue_date = pending.get("issueDate")
    if not isinstance(pending_quote_no, str) or not pending_quote_no:
        _fail("pending_quote_no_missing")
    if not isinstance(pending_issue_date, str) or not pending_issue_date:
        _fail("pending_issue_date_missing")

    started_interpret = time.monotonic()
    with page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and urlparse(response.url).path == INTERPRET_PATH
        ),
        timeout=60000,
    ) as info:
        _send(page, FOLLOWUP_TEXT)
    second = info.value
    _print_bounded_interpret_timing("followup", time.monotonic() - started_interpret, second)
    if second.status != 200:
        _print_bounded_b66_interpret_failure(second)
        _fail("followup_interpret_http_" + str(second.status))
    _require_b14_completion(second, "followup")

    page.wait_for_function(
        """() => {
          const d = window.B66QuoteAppBridge.getDraft();
          return d && d.recipient && d.recipient.company === '대한건설'
            && Array.isArray(d.items) && d.items.length === 1
            && d.items[0].name === '배관'
            && d.items[0].qty === 100
            && d.items[0].unitPrice === 18000;
        }""",
        timeout=15000,
    )
    draft = _assert_quote(
        page,
        recipient="대한건설",
        item="배관",
        qty=100,
        unit_price=18000,
        grand=1980000,
    )
    same_quote_no = (draft.get("meta") or {}).get("quoteNo") == pending_quote_no
    same_issue_date = (draft.get("meta") or {}).get("issueDate") == pending_issue_date
    if not same_quote_no:
        _fail("followup_quote_no_changed")
    if not same_issue_date:
        _fail("followup_issue_date_changed")
    if page.evaluate("() => window.B66QuoteRuntimeBridge.pendingQuote()") is not None:
        _fail("pending_quote_not_cleared")
    if counters.interpret_posts != before + 2:
        _fail("partial_followup_interpret_budget_mismatch")

    _open_result_and_download(page, counters)
    print("PARTIAL_FREEFORM=PASS")
    print("MISSING_UNIT_PRICE_QUESTION=PASS")
    print("FOLLOWUP_COMPLETE=PASS")
    print("FOLLOWUP_SAME_QUOTE_NO=YES")
    print("FOLLOWUP_SAME_ISSUE_DATE=YES")
    print("FOLLOWUP_DOUBLE_ALLOCATION=0")
    print("FOLLOWUP_QUOTECORE_TOTAL=1980000")
    print("FOLLOWUP_PDF_DOWNLOAD=PASS")
    print("FOLLOWUP_PRINT_OR_PDF=PASS")


def _logout_after_verified_pdf_handoff(page) -> None:
    """Invoke existing canonical logout despite the hidden legacy 3-pane button.

    This is TEST CLEANUP, not a test of visually clicking the legacy account
    panel. A real DOM click runs the production app's registered logout handler.
    The handler itself waits for the authoritative /auth/status signed-out
    result before projecting the '로그인' button. Never treat POST alone as
    proof of logout; do not silently leave a live browser session behind.
    """
    try:
        if page.locator("#padiemLogout").count() != 1:
            _fail("logout_control_missing")
        with page.expect_response(
            lambda response: (
                response.request.method == "POST"
                and urlparse(response.url).path == "/api/padiem/auth/logout"
            ),
            timeout=15000,
        ) as info:
            # The legacy logout button remains DOM-attached but is not
            # Playwright-actionable when the 3-pane shell hides its panel.
            page.evaluate("() => document.getElementById('padiemLogout').click()")
        if not 200 <= info.value.status < 300:
            _fail("logout_http_not_2xx")
        page.wait_for_function(
            """() => {
              const button = document.getElementById('padiemAccountButton');
              const bridge = window.B66QuoteRuntimeBridge;
              const state = bridge && typeof bridge.readiness === 'function'
                ? bridge.readiness() : null;
              return !!button && button.textContent.trim() === '로그인'
                && !!state && state.authenticated === false;
            }""",
            timeout=15000,
        )
    except SmokeFailure:
        raise
    except Exception as exc:
        raise SmokeFailure("logout_canonical_cleanup_unverified") from exc
    print("CANONICAL_LOGOUT_AFTER_PDF=PASS", flush=True)


def run_live(username: str, password: str, selected_model_id: str) -> int:
    if not username or not password:
        print("B66_FINAL_HANDOFF_SMOKE=FAIL_CREDENTIAL_UNAVAILABLE")
        return 2

    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print("B66_FINAL_HANDOFF_SMOKE=FAIL_PLAYWRIGHT_UNAVAILABLE")
        return 3

    counters = Counters()
    page = None

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1100})
            page = context.new_page()

            def observe_request(request) -> None:
                parsed = urlparse(request.url)
                if request.method == "POST" and parsed.path == INTERPRET_PATH:
                    counters.interpret_posts += 1
                    if counters.interpret_posts > MAX_INTERPRET_POSTS:
                        _fail("interpret_budget_exceeded")
                if request.method == "POST" and parsed.path == PDF_PATH:
                    counters.pdf_posts += 1
                    if counters.pdf_posts > MAX_PDF_POSTS:
                        _fail("pdf_budget_exceeded")
                if _is_direct_provider(request.url):
                    counters.direct_provider_requests += 1

            page.on("request", observe_request)

            _login(page, username, password)
            print("CGI_LOGIN=PASS")
            print("ASSIGNED_SAVED_SKILL_COUNT=1")
            print("RUNTIME_READINESS=PASS")

            _require_empty_guided_slot(page)
            _guided(page, counters)
            _complete_free_form(page, counters, selected_model_id)
            _partial_followup(page, counters, selected_model_id)

            if counters.interpret_posts != MAX_INTERPRET_POSTS:
                _fail("final_interpret_budget_mismatch")
            if counters.pdf_posts != 0:
                _fail("cgi_browser_pdf_server_post_detected")
            if counters.direct_provider_requests != 0:
                _fail("browser_direct_provider_request")

            _logout_after_verified_pdf_handoff(page)
            context.close()
            browser.close()

        print("INTERPRET_POSTS=3")
        print("MAX_INTERPRET_POSTS=3")
        print("PDF_POSTS=0")
        print("MAX_PDF_POSTS=3")
        print("CERTIFIED_BROWSER_PDF_DOWNLOADS=3")
        print("BROWSER_DIRECT_PROVIDER_CALLS=0")
        print("RETRY=0")
        print("FALLBACK_FANOUT=0")
        print("PASSWORD_OUTPUT=0")
        print("COOKIE_OUTPUT=0")
        print("TOKEN_OUTPUT=0")
        print("RAW_RESPONSE_OUTPUT=0")
        print("SAVED_SKILL_MUTATION=0")
        print("PRODUCTION_DATA_MUTATION=0")
        print("B66_FINAL_HANDOFF_SMOKE=PASS")
        return 0
    except SmokeFailure as exc:
        if page is not None:
            try:
                _shot(page, "99_failure_state.png")
            except Exception:
                pass
        print("INTERPRET_POSTS=" + str(counters.interpret_posts))
        print("PDF_POSTS=" + str(counters.pdf_posts))
        print("BROWSER_DIRECT_PROVIDER_CALLS=" + str(counters.direct_provider_requests))
        print("PASSWORD_OUTPUT=0")
        print("COOKIE_OUTPUT=0")
        print("TOKEN_OUTPUT=0")
        print("RAW_RESPONSE_OUTPUT=0")
        print("B66_FINAL_HANDOFF_SMOKE=FAIL_" + str(exc))
        return 10
    except Exception as exc:
        if page is not None:
            try:
                _shot(page, "99_failure_state.png")
            except Exception:
                pass
        print("INTERPRET_POSTS=" + str(counters.interpret_posts))
        print("PASSWORD_OUTPUT=0")
        print("COOKIE_OUTPUT=0")
        print("TOKEN_OUTPUT=0")
        print("RAW_RESPONSE_OUTPUT=0")
        print("B66_FINAL_HANDOFF_SMOKE=FAIL_BROWSER_RUNTIME_" + type(exc).__name__)
        return 11


def self_test() -> int:
    assert TARGET_URL == "https://quick-quote-kr.pages.dev/"
    assert INTERPRET_PATH == "/api/padiem/b66/quote/interpret"
    assert MAX_INTERPRET_POSTS == 3
    assert RETRY == 0
    assert FALLBACK == 0
    assert _is_direct_provider("https://api.kilo.ai/x") is True
    assert _is_direct_provider("https://quick-quote-kr.pages.dev/") is False
    assert COMPLETE_TEXT == "대한건설에 배관 100미터, 미터당 18000원, 부가세 별도"
    assert PARTIAL_TEXT == "대한건설에 배관 100미터, 부가세 별도"
    assert FOLLOWUP_TEXT == "미터당 18000원"
    print("B66_FINAL_HANDOFF_SMOKE_SELF_TEST=PASS")
    print("DEFAULT_LIVE_EXECUTION=BLOCKED")
    print("MAX_INTERPRET_POSTS=3")
    print("SECRET_VALUE_OUTPUT=0")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--authorized-live-run", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if args.self_test:
        return self_test()
    if not args.authorized_live_run:
        print("B66_FINAL_HANDOFF_SMOKE=FAIL_AUTHORIZATION_REQUIRED")
        print("DEFAULT_LIVE_EXECUTION=BLOCKED")
        return 1

    return run_live(
        os.getenv("QA_MANUAL_USERNAME", ""),
        os.getenv("QA_MANUAL_PASSWORD", ""),
        os.getenv("B66_CGI_SELECTED_MODEL_ID", ""),
    )


if __name__ == "__main__":
    raise SystemExit(main())
