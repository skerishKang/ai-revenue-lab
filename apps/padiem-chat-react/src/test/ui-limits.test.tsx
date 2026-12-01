import { afterEach, describe, expect, it, vi } from "vitest";
import { render } from "@testing-library/react";
import { AutomationView, CalendarView } from "../components/WorkspaceViews";
import { MEMBER_UI_LIMITS, parseUiLimits, UiLimitsContext } from "../lib/ui-limits";

afterEach(() => vi.unstubAllGlobals());

describe("verified server UI limits (#9099)", () => {
  it("defaults to existing member input limits when authentication or evidence is missing", () => {
    expect(parseUiLimits(null)).toEqual(MEMBER_UI_LIMITS);
    expect(parseUiLimits({ authenticated: false, ui_limits: { automation_name_chars: null } }))
      .toEqual(MEMBER_UI_LIMITS);
    expect(parseUiLimits({ authenticated: true, ui_limits: { automation_name_chars: "admin" } }))
      .toEqual(MEMBER_UI_LIMITS);
  });

  it("shows exact receiving bounds to verified administrators", () => {
    const limits = parseUiLimits({
      authenticated: true,
      ui_limits: {
        automation_name_chars: 256,
        automation_expression_chars: 128,
        calendar_memo_chars: 4000,
        sidebar_search_chars: null,
        chat_message_chars: null,
      },
    });
    vi.stubGlobal("fetch", vi.fn(async () =>
      new Response(JSON.stringify({ ok: true, rules: [], items: [] }), { status: 200 }),
    ));
    render(
      <UiLimitsContext.Provider value={limits}>
        <AutomationView />
        <CalendarView />
      </UiLimitsContext.Provider>,
    );
    expect((document.getElementById("clawAutomationCreateName") as HTMLInputElement).maxLength).toBe(256);
    expect((document.getElementById("clawAutomationCreateExpression") as HTMLInputElement).maxLength).toBe(128);
    expect((document.getElementById("calendarRecordContent") as HTMLTextAreaElement).maxLength).toBe(4000);
  });

  it("preserves member input lengths and does not mistake Max membership for admin", () => {
    const limits = parseUiLimits({ authenticated: true, member_grade: "max" });
    expect(limits).toEqual(MEMBER_UI_LIMITS);
    vi.stubGlobal("fetch", vi.fn(async () =>
      new Response(JSON.stringify({ ok: true, rules: [] }), { status: 200 }),
    ));
    render(<UiLimitsContext.Provider value={limits}><AutomationView /></UiLimitsContext.Provider>);
    expect((document.getElementById("clawAutomationCreateName") as HTMLInputElement).maxLength).toBe(120);
  });
});
