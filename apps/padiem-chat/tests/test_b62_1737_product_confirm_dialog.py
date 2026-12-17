# #8060: shipped reads live in _support; assertions stay here.
from _r5_function_source import function_body
from _support.final_share_source import locale_source, shared_read

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"


def read(name: str) -> str:
    return shared_read(STATIC / name)


def test_native_destructive_confirm_is_removed() -> None:
    app = read("app.js")
    # deleteConversation moved into chat-history-module.js (#7216 R5 step 3)
    # and project destructive actions into chat-project-module.js (R5); the
    # native-confirm ban and confirm-dialog count cover all three sources.
    module = read("chat-history-module.js")
    project = read("chat-project-module.js")
    outputs = read("outputs.js")
    a11y = read("a11y.js")

    assert "window.confirm(" not in app
    assert "window.confirm(" not in module
    assert "window.confirm(" not in project
    assert "window.confirm(" not in outputs
    assert "window.confirm(" not in a11y
    confirm = "PadiemConfirmDialog.confirm({"
    # #9911: 프로젝트 자체 영구 삭제 확인 1개와 메모 영구 삭제 확인 1개가
    # chat-project-module.js에 추가됐다.
    # #9911: 대화 휴지통의 완전 삭제 확인 1개가 chat-history-module.js에 추가됐다.
    # app.js 0 + history 2 + project 5 (기존 파일 확인 포함).
    assert app.count(confirm) + module.count(confirm) + project.count(confirm) == 7
    assert outputs.count("PadiemConfirmDialog.confirm({") == 1


def test_shared_first_party_dialog_has_accessible_contract() -> None:
    source = read("a11y.js")

    for token in (
        'dialog.id = "confirmDialog"',
        'dialog.setAttribute("aria-labelledby", "confirmDialogTitle")',
        'dialog.setAttribute("aria-describedby", "confirmDialogMessage")',
        'cancelButton.id = "confirmDialogCancel"',
        'confirmButton.id = "confirmDialogConfirm"',
        'dialog.addEventListener("cancel"',
        'event.key !== "Tab"',
        "current.returnFocus.focus()",
        "dialog.showModal()",
        "cancelButton.focus()",
        "if (active || dialog.open) return Promise.resolve(false)",
    ):
        assert token in source


def test_delete_calls_remain_after_explicit_confirmation() -> None:
    app = read("app.js")
    # deleteConversation moved into chat-history-module.js (#7216 R5 step 3);
    # its confirm -> guard -> DELETE order is pinned against the module body.
    module = read("chat-history-module.js")
    outputs = read("outputs.js")

    for function_name in ("deleteProjectFile", "deleteProject", "deleteConversation"):
        if function_name == "deleteConversation":
            start = module.index(f"async function {function_name}")
            end = module.find("\n  async function ", start + 1)
            block = module[start:] if end < 0 else module[start:end]
        else:
            block = function_body(function_name, prefix="async function ", end="\n      }")
        confirm_at = block.index("await window.PadiemConfirmDialog.confirm")
        guard_at = block.index("if (!confirmed) return")
        delete_at = block.index('method: "DELETE"')
        assert confirm_at < guard_at < delete_at

    start = outputs.index("async function deleteOutput")
    end = outputs.find("\n  outputsNavButton", start)
    block = outputs[start:end]
    confirm_at = block.index("await window.PadiemConfirmDialog.confirm")
    guard_at = block.index("if (!confirmed) return")
    delete_at = block.index('method: "DELETE"')
    assert confirm_at < guard_at < delete_at


def test_dialog_is_themed_for_every_product_theme() -> None:
    css = read("accessibility-polish.css")

    for selector in (
        ".confirm-dialog",
        ".confirm-dialog-panel",
        ".confirm-dialog-actions",
        ".confirm-dialog-cancel",
        ".confirm-dialog-confirm",
        'html:is([data-theme="dark"], [data-theme="cinematic"])',
        'html[data-theme="padiem-home"] {',
        'html[data-theme="padiem-glass"] {',
    ):
        assert selector in css

    assert "min-height: 44px" in css
    assert "min-height: 48px" in css

    # The original panel/cancel/copy values are still owned by exact theme
    # roles, while the consumer selectors no longer override every theme.
    expected_roles = (
        "--c3-confirm-panel-bg: #1a1b1f;",
        "--c3-confirm-panel-edge: rgba(255, 255, 255, .14);",
        "--c3-confirm-panel-ink: #f4f5f6;",
        "--c3-confirm-muted-ink: rgba(255, 255, 255, .72);",
        "--c3-confirm-cancel-bg: #22242a;",
        "--c3-confirm-cancel-edge: rgba(255, 255, 255, .16);",
        "--c3-confirm-cancel-ink: #f4f5f6;",
        "--c3-confirm-panel-bg: #f5f7f9;",
        "--c3-confirm-panel-ink: #1d2833;",
        "--c3-confirm-panel-bg: linear-gradient(155deg, rgba(250, 252, 253, .96), rgba(236, 241, 244, .92));",
        "--c3-confirm-panel-shadow: 0 30px 90px rgba(17, 25, 33, .26), inset 0 1px 0 rgba(255, 255, 255, .86);",
        "--c3-confirm-panel-blur: blur(30px) saturate(106%);",
        "--c3-confirm-muted-ink: #46535f;",
        "--c3-confirm-cancel-bg: rgba(255, 255, 255, .68);",
        "--c3-confirm-cancel-edge: rgba(73, 86, 98, .18);",
        "--c3-confirm-cancel-ink: #24313b;",
    )
    assert all(role in css for role in expected_roles)
    for property_use in (
        "background: var(--c3-confirm-panel-bg, var(--panel));",
        "color: var(--c3-confirm-panel-ink, var(--text));",
        "color: var(--c3-confirm-muted-ink, var(--muted));",
        "background: var(--c3-confirm-cancel-bg, var(--panel));",
        "color: var(--c3-confirm-cancel-ink, inherit);",
        "border-color: var(--line-veil-haze);",
        "color: var(--text-panel-ink);",
        "backdrop-filter: var(--c3-confirm-panel-blur);",
    ):
        assert property_use in css
    assert 'html[data-theme="dark"] .confirm-dialog-panel' not in css
    assert 'html[data-theme="cinematic"] .confirm-dialog-panel' not in css


def test_c4_confirm_dialog_keeps_exact_fixed_palette_as_tokens() -> None:
    """The five-theme dialog colors remain unchanged when C4 literals are tokenized."""
    css = read("accessibility-polish.css")
    tokens = read("padiem-tokens.css")

    expected = {
        "--library-dialog-dim": "rgba(15, 19, 25, 0.46)",
        "--confirm-dialog-panel-shadow": "0 28px 80px rgba(15, 19, 25, .24)",
        "--confirm-dialog-danger-bg": "#8e2f2f",
        "--confirm-dialog-danger-hover-bg": "#772626",
        "--confirm-dialog-danger-text": "#ffffff",
    }
    for name, value in expected.items():
        assert f"{name}: {value};" in tokens

    for declaration in (
        "background: var(--library-dialog-dim);",
        "box-shadow: var(--c3-confirm-panel-shadow, var(--confirm-dialog-panel-shadow));",
        "border: 1px solid var(--confirm-dialog-danger-bg);",
        "background: var(--confirm-dialog-danger-bg);",
        "color: var(--confirm-dialog-danger-text);",
        "background: var(--confirm-dialog-danger-hover-bg);",
        "border-color: var(--confirm-dialog-danger-hover-bg);",
    ):
        assert declaration in css

    # The same dialog paint must not silently revert to component-owned colors.
    for old in (
        "background: rgba(15, 19, 25, .46);",
        "box-shadow: 0 28px 80px rgba(15, 19, 25, .24);",
        "border: 1px solid #8e2f2f;",
        "background: #8e2f2f;",
        "color: #ffffff;",
        "background: #772626;",
        "border-color: #772626;",
    ):
        assert old not in css
