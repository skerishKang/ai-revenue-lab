import { createContext, useContext } from "react";

export interface UiLimits {
  automation_name_chars: number | null;
  automation_expression_chars: number | null;
  calendar_memo_chars: number | null;
  sidebar_search_chars: number | null;
  chat_message_chars: number | null;
}

// Member values are a fail-closed fallback when the server is absent/invalid.
export const MEMBER_UI_LIMITS: Readonly<UiLimits> = Object.freeze({
  automation_name_chars: 120, // tier-limit-keep: 5 existing member automation name
  automation_expression_chars: 120, // tier-limit-keep: 5 existing member expression
  calendar_memo_chars: 2000, // tier-limit-keep: 5 existing member calendar note
  sidebar_search_chars: 80, // tier-limit-keep: 5 existing member search
  chat_message_chars: 8000, // tier-limit-keep: 5 existing member mobile composer
});

export function parseUiLimits(status: unknown): UiLimits {
  const auth = status as { authenticated?: unknown; ui_limits?: unknown } | null;
  if (auth?.authenticated !== true || !auth.ui_limits || typeof auth.ui_limits !== "object") {
    return { ...MEMBER_UI_LIMITS };
  }
  const incoming = auth.ui_limits as Record<string, unknown>;
  const result = { ...MEMBER_UI_LIMITS };
  for (const key of Object.keys(result) as (keyof UiLimits)[]) {
    const value = incoming[key];
    if (value === null || (typeof value === "number" && Number.isSafeInteger(value) && value > 0)) {
      result[key] = value;
    }
  }
  return result;
}

export const UiLimitsContext = createContext<UiLimits>({ ...MEMBER_UI_LIMITS });
export function useUiLimits(): UiLimits {
  return useContext(UiLimitsContext);
}
