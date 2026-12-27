/* Safe readable text for an a2ui card that strict rendering refused. */
(() => {
  "use strict";
  const BLOCKED = new Set(["__proto__", "constructor", "prototype"]);
  const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const own = (target, key) => Object.prototype.hasOwnProperty.call(target, key);

  function parse(input) {
    const text = String(input == null ? "" : input).trim();
    if (!text) return null;
    let value;
    try {
      value = JSON.parse(text);
    } catch (_) {
      try {
        value = text.split(/\r?\n/).filter((line) => line.trim()).map((line) => JSON.parse(line));
      } catch (__) {
        return null;
      }
    }
    const messages = Array.isArray(value) ? value : [value];
    return messages.length && messages.every(isObject) ? messages : null;
  }

  function pointerParts(path) {
    if (typeof path !== "string" || path[0] !== "/") return null;
    const parts = path === "/" ? [] : path.slice(1).split("/")
      .map((part) => part.replace(/~1/g, "/").replace(/~0/g, "~"));
    return parts.some((part) => BLOCKED.has(part)) ? null : parts;
  }

  function readPath(data, path) {
    const parts = pointerParts(path);
    if (!parts) return undefined;
    let cursor = data;
    for (const part of parts) {
      if (cursor === null || typeof cursor !== "object" || !own(cursor, part)) return undefined;
      cursor = cursor[part];
    }
    return cursor;
  }

  function writePath(data, path, value) {
    const parts = pointerParts(path == null ? "/" : path);
    if (!parts) return;
    if (!parts.length) return;
    let cursor = data;
    for (const part of parts.slice(0, -1)) {
      if (!own(cursor, part) || !isObject(cursor[part])) cursor[part] = {};
      cursor = cursor[part];
    }
    const last = parts[parts.length - 1];
    if (value === null) delete cursor[last];
    else cursor[last] = value;
  }

  function toText(value) {
    if (value === null || value === undefined) return "";
    if (typeof value === "string") return value;
    if (typeof value === "number" || typeof value === "boolean") return String(value);
    return "";
  }

  // A short card holds only its content, so its words are read straight from it.
  // Input labels stay out: a refused input card may name something it must not ask.
  function shortParts(card) {
    const list = (value) => (Array.isArray(value) ? value : []);
    const cells = (row) => list(row).map(toText).join(" | ");
    const steps = list(card.steps).map((step) => (isObject(step) ? toText(step.label) : ""));
    const lines = [card.text, card.to, card.subject, card.body, cells(card.columns), ...list(card.rows).map(cells), ...steps];
    return { lines: lines.map(toText).filter((line) => line.trim()), options: list(card.options).map(toText).filter((option) => option.trim()) };
  }

  function parts(input) {
    const messages = parse(input);
    if (!messages) return null;
    if (messages.some((message) => own(message, "card"))) {
      const shown = messages.map(shortParts);
      const found = { lines: shown.flatMap((one) => one.lines), options: shown.flatMap((one) => one.options) };
      return found.lines.length || found.options.length ? found : null;
    }
    const surfaces = new Map();
    for (const message of messages) {
      const created = message.createSurface;
      if (isObject(created) && typeof created.surfaceId === "string") {
        const components = new Map();
        if (Array.isArray(created.components)) {
          for (const def of created.components) {
            if (isObject(def) && typeof def.id === "string") components.set(def.id, def);
          }
        }
        surfaces.set(created.surfaceId, {
          data: isObject(created.dataModel) ? created.dataModel : {}, components,
        });
      }
      const updated = message.updateComponents;
      if (updated && surfaces.has(updated.surfaceId) && Array.isArray(updated.components)) {
        const surface = surfaces.get(updated.surfaceId);
        for (const def of updated.components) {
          if (isObject(def) && typeof def.id === "string") surface.components.set(def.id, def);
        }
      }
      const model = message.updateDataModel;
      if (model && surfaces.has(model.surfaceId)) {
        writePath(surfaces.get(model.surfaceId).data, model.path,
          model.value === undefined ? null : model.value);
      }
    }
    const lines = [];
    const options = [];
    const orderOf = (surface) => {
      if (!surface.components.has("root")) return null;
      const seen = new Set();
      const order = [];
      let broken = false;
      const visit = (id) => {
        if (broken || typeof id !== "string") return;
        if (seen.has(id)) {
          broken = true;
          return;
        }
        const def = surface.components.get(id);
        if (!def) return;
        seen.add(id);
        order.push(id);
        if (typeof def.child === "string") visit(def.child);
        if (Array.isArray(def.children)) def.children.forEach((child) => visit(child));
      };
      try {
        visit("root");
      } catch (_) {
        broken = true;
      }
      return broken ? null : order;
    };
    const singleLine = (text) => text.replace(/\s+/g, " ").trim();
    const keepLines = (text) => text.replace(/\r\n?/g, "\n").split("\n")
      .map((line) => line.replace(/\s+/g, " ").trim()).filter(Boolean).join("\n");
    surfaces.forEach((surface) => {
      const childIds = new Set();
      surface.components.forEach((def) => {
        if (def && def.component === "Button" && typeof def.child === "string") childIds.add(def.child);
      });
      const order = orderOf(surface) || Array.from(surface.components.keys());
      order.forEach((id) => {
        const def = surface.components.get(id);
        if (!def || def.component !== "Text") return;
        const raw = def.text;
        let text = "";
        if (typeof raw === "string") text = raw;
        else if (typeof raw === "number" || typeof raw === "boolean") text = String(raw);
        else if (isObject(raw) && own(raw, "@path")) text = toText(readPath(surface.data, raw["@path"]));
        const option = childIds.has(def.id);
        text = option ? singleLine(text) : keepLines(text);
        if (!text) return;
        (option ? options : lines).push(text);
      });
    });
    if (!lines.length && !options.length) return null;
    return { lines, options };
  }

  function text(input) {
    const value = parts(input);
    if (!value) return null;
    return value.lines.concat(value.options.map((option) => "- " + option)).join("\n");
  }

  const api = Object.freeze({ parts, text });
  if (typeof window !== "undefined") window.PadiemA2uiFallback = api;
  if (typeof module === "object" && module.exports) module.exports = api;
})();
