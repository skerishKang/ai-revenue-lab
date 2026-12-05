# #7811 C3 glass gutter-alignment: per-rule decisions

Target: `apps/padiem-chat/static/padiem-glass-gutter-alignment.css`
Base: main `6d2f6e25a0b4769b4765d85f6fb48575b08d6be5`

Measured shape at the base: 18 rules, 29 declarations, 23 `data-theme` selector
references, zero colour declarations, zero `!important`, zero local imports.

A raw text grep finds seven `#`-prefixed tokens, but all seven are issue
references inside comments (`#1422`, `#1423`, `#1424`, `#1425`, `#1427`,
`#1887`, `#8008`). The comment-stripped audit reports no colour declarations,
so there is nothing to move into a paint token.

Prior paint work: #9409 replaced the repeated avatar width (`32px`, two sites)
with the existing glass role `--glass-brand-avatar`. An attempted
`--glass-gutter-content-width` calc token was reverted in the same PR because
`var()` inside a custom property resolves at the defining element (the 1920
viewport computed-value test caught it). The sheet keeps its three layout
variables as glass layout values.

## Rule-by-rule (18 blocks)

| # | Selector (normalized) | Declarations | Kind | Decision |
|---:|---|---|---|---|
| 1 | `html[data-theme="padiem-glass"] body .app-shell:is([data-state="chat"],[data-state="claw"])` | `--padiem-chat-meta-gap: 12px` | layout variable | retained as glass layout |
| 2 | `html[data-theme="padiem-glass"] body .app-shell[data-state="chat"]` | `--padiem-chat-reading-measure: 76ch`, `--padiem-chat-inner-gutter: clamp(24px, 2.5vw, 35px)` | layout variables | retained as glass layout |
| 3 | `... .app-shell[data-state="chat"] .conversation` | `padding-inline: var(--padiem-chat-inner-gutter)` | layout | retained; reads the layout variable |
| 4 | `... .app-shell[data-state="chat"] .message-list` | `width: 100%`, `margin-inline: 0` | layout | retained as glass layout |
| 5 | `... .app-shell[data-state="chat"] .assistant-body`, `.assistant-content` | `width: 100%`, `max-width: none` | layout | retained as glass layout |
| 6 | `... .app-shell:is([data-state="chat"],[data-state="claw"]) .assistant-message` | `grid-template-columns: var(--glass-brand-avatar) minmax(0, 1fr)`, `gap: var(--padiem-chat-meta-gap)` | layout reading role tokens | retained; already token-consuming (#9409) |
| 7 | `... .app-shell:is([data-state="chat"],[data-state="claw"]) .assistant-meta` | `margin-bottom: 6px` | layout | retained as glass layout |
| 8 | `... .app-shell:is([data-state="chat"],[data-state="claw"]) .error-box` | `box-sizing: border-box`, `max-width: 100%` | layout | retained as glass layout |
| 9 | `... .app-shell[data-state="chat"] .assistant-content > .rich-response` | `width: calc(100% + var(--padiem-chat-inner-gutter))`, `max-width: none` | layout | retained; calc reads the layout variable (token split reverted in #9409) |
| 10 | `... .app-shell[data-state="chat"] .assistant-content > .error-box` | `box-sizing`, `width: calc(100% - var(--glass-brand-avatar) - var(--padiem-chat-meta-gap))`, `max-width: 100%`, `min-width: 0` | layout | retained; calc reads role and layout variables |
| 11 | `... .app-shell[data-state="chat"] .rich-response-paragraph`, `-heading`, `-list`, `-quote`, `.assistant-content > p:not(.rich-response-source)` | `max-inline-size: min(var(--padiem-chat-reading-measure), 100%)` | layout | retained; reads the layout variable |
| 12 | `... .app-shell[data-state="chat"] .user-message` | `width: calc(100% + var(--padiem-chat-inner-gutter))`, `padding-left: clamp(36px, 8vw, 96px)` | layout | retained as glass layout |
| 13 | `... .app-shell[data-state="chat"] .user-message .message-bubble` | `margin-left: auto`, `max-width: min(660px, 88%)` | layout | retained as glass layout |
| 14 | `(max-width: 920px)` `.app-shell:is(...)` | `--padiem-chat-meta-gap: 10px` | responsive layout variable | retained as glass layout |
| 15 | `(max-width: 920px)` `.app-shell[data-state="chat"]` | `--padiem-chat-inner-gutter: clamp(14px, 4vw, 24px)` | responsive layout variable | retained as glass layout |
| 16 | `(max-width: 920px)` `... .user-message` | `padding-left: 30px` | responsive layout | retained as glass layout |
| 17 | `(max-width: 620px)` `... .user-message` | `padding-left: 24px` | responsive layout | retained as glass layout |
| 18 | `(max-width: 620px)` `... .user-message .message-bubble` | `max-width: min(620px, 92%)` | responsive layout | retained as glass layout |

## Result

- Paint declarations moved to role tokens: 0 (none existed at the base).
- New tokens: 0.
- Rules deleted: 0.
- `!important` added or removed: 0 / 0.
- Sheet is not empty, so it stays as the Glass-only layout sheet.
- Every selector starts with `html[data-theme="padiem-glass"]` (pinned by test).
- No colour literals and no `!important` (pinned by test).
- Layout values and their `max-width: 920px` / `max-width: 620px` overrides are
  pinned by test so the sheet cannot silently drift.

## Allowlist judgment

The sheet qualifies for the permanent theme-specific layout list at C7
confirmation. Verified conditions:

- Glass-only selectors (every selector starts with the glass theme).
- No priority overrides (`!important` count is zero).
- No colour declarations; paint comes from tokens.
- Scope is Glass-only conversation/composer gutter alignment for the chat and
  claw states, with bounded tablet/mobile adjustments.
- Loaded once by `index.html` between `padiem-glass-brand-polish.css` and
  `padiem-cinematic-chat.css`.

This mirrors the existing permanent entry `padiem-glass-panel-layout.css`.
This change records the judgment and does not edit the allowlist document.

## Evidence

- Pixel comparison and control pair: `pixel_evidence.json`.
- Tamper trial: `tamper_glass_report.json`.
- Structural metrics before/after: `structure_baseline.json`.
