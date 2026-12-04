# #7811 C3 dark contrast: per-rule decisions

One source sheet plus dark token definitions. Exact-value token migration: 52/52 colored declarations.
The dark selector overrides are intentionally still present pending shared component absorption.

| Base line | Selector | Tokenized paints | Unchanged layout/inheritance | Priority decision |
|---:|---|---:|---|---|
| 1 | `html[data-theme="dark"] body .app-shell .sidebar` | 2 | none | no priority; base owner not yet absorbed |
| 6 | `html[data-theme="dark"] body .app-shell :is(.side-item,.recent-item,.new-chat,.settings-button,.sidebar-account)` | 1 | none | no priority; base owner not yet absorbed |
| 9 | `html[data-theme="dark"] body .app-shell :is(.side-item,.recent-item,.new-chat,.settings-button):not(:disabled):hover` | 2 | none | no priority; base owner not yet absorbed |
| 12 | `html[data-theme="dark"] body .app-shell :is(.recent-section h2,.section-heading-row h2,.sidebar-footer,.sidebar-bott...` | 1 | none | original priority retained (observed pixel difference) |
| 15 | `html[data-theme="dark"] body .app-shell .topbar` | 2 | none | no priority; base owner not yet absorbed |
| 16 | `html[data-theme="dark"] body .app-shell :is(.brand,.empty-state h1,.assistant-content,.claw-workspace-title)` | 1 | none | no priority; base owner not yet absorbed |
| 17 | `html[data-theme="dark"] body .app-shell .composer, html[data-theme="dark"] body .app-shell[data-state="chat"] .compo...` | 4 | border-radius | no priority; base owner not yet absorbed |
| 26 | `html[data-theme="dark"] body .app-shell .composer:focus-within` | 2 | none | no priority; base owner not yet absorbed |
| 29 | `html[data-theme="dark"] body .app-shell .composer textarea, html[data-theme="dark"] body .app-shell #messageInput` | 2 | background | no priority; base owner not yet absorbed |
| 33 | `html[data-theme="dark"] body .app-shell .composer textarea::placeholder, html[data-theme="dark"] body .app-shell #me...` | 1 | opacity | no priority; base owner not yet absorbed |
| 37 | `html[data-theme="dark"] body .app-shell .composer :is(.tool-button,.model-picker,.claw-model-choice select)` | 3 | none | no priority; base owner not yet absorbed |
| 40 | `html[data-theme="dark"] body .app-shell .composer :is(.tool-button,.model-picker):hover:not(:disabled)` | 1 | none | no priority; base owner not yet absorbed |
| 43 | `html[data-theme="dark"] body .app-shell .composer .send-button:not(:disabled)` | 3 | none | no priority; base owner not yet absorbed |
| 46 | `html[data-theme="dark"] body .app-shell :is(.message-bubble,.starter,.model-pill,.login-button)` | 2 | none | no priority; base owner not yet absorbed |
| 49 | `html[data-theme="dark"] body .app-shell .assistant-message .assistant-content` | 1 | none | no priority; base owner not yet absorbed |
| 50 | `html[data-theme="dark"] body .app-shell :is(.settings-dialog,.settings-panel,.dialog-panel,[role="dialog"])` | 2 | none | no priority; base owner not yet absorbed |
| 53 | `html[data-theme="dark"] body .app-shell :is(.settings-dialog,.settings-panel) :is(h2,h3,label,p,span), html[data-the...` | 0 | color | no priority; base owner not yet absorbed |
| 57 | `html[data-theme="dark"] body .app-shell :is(.settings-dialog,.settings-panel) :is(input,select,button:not(.close-but...` | 1 | none | no priority; base owner not yet absorbed |
| 60 | `html[data-theme="dark"] body .app-shell :is(.source-card,.rich-block,.output-card,.document-card,.project-card,.proj...` | 3 | none | no priority; base owner not yet absorbed |
| 63 | `html[data-theme="dark"] body .app-shell :is(.source-card,.rich-block,.output-card,.document-card,.project-card) :is(...` | 1 | none | no priority; base owner not yet absorbed |
| 66 | `html[data-theme="dark"] body .app-shell :is(.error-box,.error-banner)` | 3 | none | no priority; base owner not yet absorbed |
| 67 | `html[data-theme="dark"] body .app-shell :is(button,input,textarea,select):focus-visible` | 1 | outline-offset | no priority; base owner not yet absorbed |
| 68 | `html[data-theme="dark"] body .app-shell .settings-panel` | 3 | none | no priority; base owner not yet absorbed |
| 78 | `html[data-theme="dark"] body .app-shell .settings-dialog :is(.settings-header, .settings-section, .settings-footer)` | 1 | none | no priority; base owner not yet absorbed |
| 81 | `html[data-theme="dark"] body .app-shell .settings-dialog :is(h2, h3), html[data-theme="dark"] body .app-shell .setti...` | 1 | none | no priority; base owner not yet absorbed |
| 85 | `html[data-theme="dark"] body .app-shell .settings-dialog :is(.settings-header p, .settings-label), html[data-theme="...` | 1 | none | no priority; base owner not yet absorbed |
| 89 | `html[data-theme="dark"] body .app-shell .settings-dialog :is(.theme-option, .language-option):not([aria-pressed="tru...` | 0 | background,border-color,color | original priority retained (observed pixel difference) |
| 94 | `html[data-theme="dark"] body .app-shell .settings-dialog :is(.theme-option, .language-option):not([aria-pressed="tru...` | 0 | background | no priority; base owner not yet absorbed |
| 98 | `html[data-theme="dark"] body .app-shell :is(.settings-dialog, .settings-advanced-view) .settings-action:not(.setting...` | 0 | background,border-color,color | no priority; base owner not yet absorbed |
| 103 | `html[data-theme="dark"] body .app-shell :is(.settings-dialog, .settings-advanced-view) .settings-action-danger` | 2 | none | no priority; base owner not yet absorbed |
| 107 | `html[data-theme="dark"] body .app-shell .settings-dialog .settings-close` | 0 | border-color,color | no priority; base owner not yet absorbed |
| 113 | `html[data-theme="dark"] body .app-shell .settings-advanced-view .advanced-menu-link.selected` | 2 | none | no priority; base owner not yet absorbed |
| 117 | `html[data-theme="dark"] body .app-shell .settings-advanced-view :is(.settings-delete-description)` | 1 | none | no priority; base owner not yet absorbed |
| 120 | `html[data-theme="dark"] body .app-shell .settings-advanced-view .settings-delete-input` | 2 | background | no priority; base owner not yet absorbed |

## Measured priority and deferred scope

Removing the original secondary-copy priority changed 2,185 pixels on the dark conversation screen.
Removing the original unpressed settings-choice priority changed 1,694 pixels in the dark settings dialog.
These two preexisting priorities retain explicit winner comments. No new priority was added.
All originally existing dark-only layout, opacity and inheritance values are unchanged; full removal needs another base-sheet review.
Original paint order/value SHA-256 (resolved token values): 2354efc6708d6281d4e290c79b34533672e71a9e5027bb2d60e23469075c0ef8

## Token use table

| Dark role token | Original painted value | Uses |
|---|---|---:|
| `--dark-contrast-assistant-base-ink` | `#f0f6fb` | 1 |
| `--dark-contrast-assistant-base-ink-2` | `#ebf4fc` | 1 |
| `--dark-contrast-composer-base-border` | `1px solid #597285` | 1 |
| `--dark-contrast-composer-base-caret` | `#f5faff` | 1 |
| `--dark-contrast-composer-base-edge` | `#61788b` | 1 |
| `--dark-contrast-composer-base-ink` | `#f0f7fc` | 1 |
| `--dark-contrast-composer-base-ink-2` | `#f5faff` | 1 |
| `--dark-contrast-composer-base-ink-3` | `#e7f3fc` | 1 |
| `--dark-contrast-composer-base-shadow` | `0 10px 34px rgba(0,0,0,.31)` | 1 |
| `--dark-contrast-composer-base-surface` | `#263440` | 1 |
| `--dark-contrast-composer-base-surface-2` | `#334655` | 1 |
| `--dark-contrast-composer-focus-edge` | `#a6d9f8` | 1 |
| `--dark-contrast-composer-focus-shadow` | `0 0 0 3px rgba(150,205,240,.22),0 10px 34px rgba(0,0,0,.31)` | 1 |
| `--dark-contrast-composer-hover-surface` | `#405b70` | 1 |
| `--dark-contrast-composer-placeholder-ink` | `#b9ccdb` | 1 |
| `--dark-contrast-composer-send-base-edge` | `#a2d5f5` | 1 |
| `--dark-contrast-composer-send-base-ink` | `#132637` | 1 |
| `--dark-contrast-composer-send-base-surface` | `#a2d5f5` | 1 |
| `--dark-contrast-error-base-edge` | `#a95c62` | 1 |
| `--dark-contrast-error-base-ink` | `#ffdedb` | 1 |
| `--dark-contrast-error-base-surface` | `#432b2d` | 1 |
| `--dark-contrast-focus-focus-outline` | `#a2d6f7` | 1 |
| `--dark-contrast-message-card-base-edge` | `#435d72` | 1 |
| `--dark-contrast-message-card-base-ink` | `#edf6fe` | 1 |
| `--dark-contrast-rich-card-base-edge` | `#4b6375` | 1 |
| `--dark-contrast-rich-card-base-ink` | `#e8f3fb` | 1 |
| `--dark-contrast-rich-card-base-ink-2` | `#c4d5e2` | 1 |
| `--dark-contrast-rich-card-base-surface` | `#202f3d` | 1 |
| `--dark-contrast-settings-advanced-base-ink` | `#f2f7fb` | 1 |
| `--dark-contrast-settings-advanced-base-ink-2` | `#9fb3c4` | 1 |
| `--dark-contrast-settings-advanced-selected-ink` | `#fff` | 1 |
| `--dark-contrast-settings-advanced-selected-surface` | `rgba(159, 192, 221, .16)` | 1 |
| `--dark-contrast-settings-danger-base-edge` | `rgba(255, 138, 128, .45)` | 1 |
| `--dark-contrast-settings-danger-base-ink` | `#ff8a80` | 1 |
| `--dark-contrast-settings-delete-input-base-edge` | `rgba(159, 192, 221, .26)` | 1 |
| `--dark-contrast-settings-delete-input-base-ink` | `#e8f1f9` | 1 |
| `--dark-contrast-settings-delete-note-base-ink` | `#c4aa9f` | 1 |
| `--dark-contrast-settings-dialog-base-edge` | `rgba(159, 192, 221, .14)` | 1 |
| `--dark-contrast-settings-panel-base-edge` | `#4b6478` | 1 |
| `--dark-contrast-settings-panel-base-edge-2` | `#607a8e` | 1 |
| `--dark-contrast-settings-panel-base-edge-3` | `#3d566b` | 1 |
| `--dark-contrast-settings-panel-base-ink` | `#edf5fc` | 1 |
| `--dark-contrast-settings-panel-base-shadow` | `0 34px 100px rgba(0, 0, 0, .55)` | 1 |
| `--dark-contrast-settings-panel-base-surface` | `#16212b` | 1 |
| `--dark-contrast-sidebar-base-edge` | `#354d61` | 1 |
| `--dark-contrast-sidebar-base-surface` | `#101b26` | 1 |
| `--dark-contrast-sidebar-footer-base-ink` | `#bdcdda` | 1 |
| `--dark-contrast-sidebar-nav-base-ink` | `#e5f0f9` | 1 |
| `--dark-contrast-sidebar-nav-hover-ink` | `#fff` | 1 |
| `--dark-contrast-sidebar-nav-hover-surface` | `#293e4f` | 1 |
| `--dark-contrast-topbar-base-edge` | `#354e62` | 1 |
| `--dark-contrast-topbar-base-surface` | `#141e28` | 1 |
