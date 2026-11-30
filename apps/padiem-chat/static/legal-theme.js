// #8885: public legal/help documents share Chat's URL-selected five themes.
(function () {
  "use strict";

  const allowed = ["light", "dark", "cinematic", "padiem-home", "padiem-glass"];

  function chosenFrom(url) {
    try {
      const value = new URL(url).searchParams.get("theme");
      return allowed.includes(value) ? value : null;
    } catch (_) {
      return null;
    }
  }

  let theme = chosenFrom(location.href);
  if (!theme && document.referrer) {
    try {
      const previous = new URL(document.referrer);
      if (previous.origin === location.origin) theme = chosenFrom(previous.href);
    } catch (_) {
      // Invalid referrers never change the document's selected theme.
    }
  }
  if (!theme) theme = "padiem-glass";

  document.documentElement.setAttribute("data-theme", theme);
  const scheme = theme === "dark" || theme === "cinematic" ? "dark" : "light";
  let meta = document.querySelector('meta[name="color-scheme"]');
  if (!meta) {
    meta = document.createElement("meta");
    meta.name = "color-scheme";
    document.head.appendChild(meta);
  }
  meta.content = scheme;

  function retainThemeOnLinks() {
    document.querySelectorAll("a[href]").forEach((anchor) => {
      const raw = anchor.getAttribute("href");
      if (!raw || raw.startsWith("#")) return;
      try {
        const url = new URL(anchor.href);
        if (url.origin !== location.origin || !/^https?:$/.test(url.protocol)) return;
        url.searchParams.set("theme", theme);
        anchor.href = url.toString();
      } catch (_) {
        // Relative links that cannot resolve are left untouched.
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", retainThemeOnLinks, { once: true });
  } else {
    retainThemeOnLinks();
  }
})();