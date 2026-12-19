/* #9555 PR-2: theme loader for the model and key-slot admin pages.
 * The hub (/admin) reads ?theme= in admin-ops.js; Chat reads the same
 * parameter in theme-init.js and loads the glass-only sheets when the
 * chosen theme is padiem-glass. This loader gives the model pages the
 * same behavior so a theme chosen in Chat or the hub survives the move:
 * a valid ?theme= sets data-theme, and padiem-glass also loads its two
 * sheets. Without a valid parameter nothing is set and the pinned
 * palette in admin-theme.css applies exactly as before. */
(() => {
  "use strict";
  const THEMES = ["light", "dark", "cinematic", "padiem-home", "padiem-glass"];
  const GLASS_SHEETS = [
    ["./padiem-glass.css", "data-padiem-glass-theme"],
    ["./padiem-glass-portrait.css", "data-padiem-glass-portrait"],
  ];

  try {
    const asked = new URLSearchParams(location.search).get("theme");
    if (!THEMES.includes(asked)) return;
    document.documentElement.setAttribute("data-theme", asked);
    if (asked !== "padiem-glass") return;
    for (const [href, marker] of GLASS_SHEETS) {
      if (document.querySelector("link[" + marker + "]")) continue;
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = href;
      link.setAttribute(marker, "");
      document.head.appendChild(link);
    }
  } catch (_) {
    // A blocked query read leaves the pinned palette in place.
  }
})();
