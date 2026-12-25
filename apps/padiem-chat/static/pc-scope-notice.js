(function (root) {
  "use strict";

  // #5573: the admitted PC scope is a one-line notice above the result. It is
  // its own element with its own role, so it is never read or copied as part
  // of the answer text.
  function isNoticeLine(node) {
    if (!node) return false;
    if (typeof node.className === "string"
        && node.className.split(/\s+/).indexOf("pc-scope-notice") !== -1) return true;
    return Boolean(node.classList && typeof node.classList.contains === "function"
      && node.classList.contains("pc-scope-notice"));
  }

  function findNotice(content) {
    var children = content.children;
    if (!children) return null;
    for (var i = 0; i < children.length; i += 1) {
      if (isNoticeLine(children[i])) return children[i];
    }
    return null;
  }

  function render(content, notice) {
    if (!content || typeof content.insertBefore !== "function") return null;
    if (typeof notice !== "string" || !notice) return null;
    var line = findNotice(content);
    if (line) {
      line.textContent = notice;
    } else {
      line = root.document.createElement("p");
      line.className = "pc-scope-notice";
      line.setAttribute("role", "note");
      line.textContent = notice;
    }
    // Always the first child: the notice describes the scope of the result
    // below it, whether the answer is already drawn (live stream completion)
    // or the container was just cleared (JSON answer, recovered result).
    if (content.firstChild !== line) {
      if (Array.isArray(content.children)) {
        var at = content.children.indexOf(line);
        if (at >= 0) content.children.splice(at, 1);
      }
      content.insertBefore(line, content.firstChild || null);
    }
    return line;
  }

  function value(result) {
    if (!result || typeof result !== "object") return null;
    var notice = result.scope_notice;
    return typeof notice === "string" && notice ? notice : null;
  }

  root.PadiemChatPcScopeNotice = Object.freeze({ render: render, value: value });
})(typeof window !== "undefined" ? window : globalThis);
