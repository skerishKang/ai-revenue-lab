/* A2UI chart drawing (#9655). Draws the bar, line and pie charts that
 * a2ui-renderer.js has already read and checked, as plain SVG in this page:
 * no library, no address, no markup from model text (textContent only), no
 * style sheet. Colours are the shared theme tokens, so light and dark follow
 * the site. a2ui-chat-mount.js loads this file when the first chart appears.
 */
(function (root) {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const CHART_ACCENT = "var(--accent-strong, currentColor)";
  // Each series differs by shape and dash or fill, never by colour alone.
  const CHART_MARKS = ["M-4 0a4 4 0 1 0 8 0a4 4 0 1 0-8 0z", "M-4-4H4V4H-4z", "M0-5L5 4H-5z", "M0-5L5 0L0 5L-5 0z"];
  const CHART_DASHES = ["none", "7 4", "2 4", "10 3 2 3"];
  const CHART_FILLS = ["1", "0.3", "0.65", "0.1"];
  const CHART_FONT = 13;
  const CHART_LEADING = 18;
  const CHART_PAD = 12;
  const CHART_PLOT = 180;
  const CHART_RADIUS = 96;

  // Share of the scale (0..1). Divided by the peak first so huge values never overflow.
  const chartRatio = (chart, number) => (number / chart.peak - chart.low / chart.peak) / ((chart.high / chart.peak - chart.low / chart.peak) || 1);

  function chartPen(svg, width) {
    const doc = svg.ownerDocument;
    const brush = doc.createElement("canvas").getContext("2d");
    if (brush) brush.font = CHART_FONT + "px " + (doc.defaultView.getComputedStyle(svg).fontFamily || "sans-serif");
    const wide = (text) => (brush ? brush.measureText(text).width : text.length * CHART_FONT);
    const put = (tag, attributes, text) => {
      const node = doc.createElementNS(SVG_NS, tag);
      for (const key of Object.keys(attributes)) node.setAttribute(key, attributes[key]);
      if (text !== undefined) node.textContent = text;
      svg.appendChild(node);
      return node;
    };
    // Long names continue on the next line; nothing is cut off.
    const wrap = (text, room) => {
      const lines = [];
      let line = "";
      for (const letter of Array.from(text.replace(/\s+/g, " "))) {
        if (line && wide(line + letter) > room) {
          const space = letter === " " ? -1 : line.lastIndexOf(" ");
          lines.push(space > 0 ? line.slice(0, space) : line);
          line = (space > 0 ? line.slice(space + 1) : "") + letter.trim();
        } else line += letter;
      }
      return lines.concat(line);
    };
    return {
      width, put, wrap,
      widest: (texts) => Math.ceil(texts.reduce((most, text) => Math.max(most, wide(text)), 0)) + 1,
      write(lines, x, y, anchor) {
        lines.forEach((line, i) => put("text", { x, y: y + i * CHART_LEADING, fill: "currentColor", "text-anchor": anchor || "start" }, line));
        return lines.length * CHART_LEADING;
      },
      rule: (x1, y1, x2, y2) => put("line", { x1, y1, x2, y2, stroke: "currentColor", "stroke-opacity": 0.45 }),
      mark: (i, x, y) => put("path", { d: CHART_MARKS[i % CHART_MARKS.length], transform: `translate(${x} ${y})`, fill: CHART_ACCENT }),
      // points: [x, y] or null for a missing value, where the line stops.
      trace(i, points) {
        const path = points.map((point, at) => (point ? (points[at - 1] ? "L" : "M") + point.join(" ") : "")).join("");
        put("path", { d: path, fill: "none", stroke: CHART_ACCENT, "stroke-width": 2, "stroke-dasharray": CHART_DASHES[i % CHART_DASHES.length] });
        points.forEach((point) => point && this.mark(i, point[0], point[1]));
      },
    };
  }

  // One row per value: name, bar (or point) and number side by side.
  function drawChartRows(pen, chart, words) {
    const room = pen.width - CHART_PAD * 2;
    const label = (one, cell) => (chart.series.length > 1 ? one.name + " " : "") + (cell.text || words.blank); // tier-limit-keep: 3 묶음이 둘 이상이면 값 옆에 묶음 이름을 적는다, 사용량 상한 아님
    const valueRoom = Math.min(pen.widest(chart.series.flatMap((one) => one.cells.map((cell) => label(one, cell)))), room * 0.4);
    const widest = pen.widest(chart.names);
    // A line runs through every row, so its names always stay in their own column.
    const beside = widest <= room * 0.28 || chart.kind === "line";
    const nameRoom = Math.min(widest, room * 0.32);
    const left = CHART_PAD + (beside ? nameRoom + 10 : 4);
    const span = CHART_PAD + room - valueRoom - 12 - left;
    const at = (number) => left + chartRatio(chart, number) * span;
    const traces = chart.series.map(() => []);
    const axis = [];
    let y = CHART_PAD;
    chart.names.forEach((name, row) => {
      const named = pen.write(pen.wrap(name, beside ? nameRoom : room), CHART_PAD, y + 13);
      if (!beside) y += named;
      const start = y;
      chart.series.forEach((one, i) => {
        const cell = one.cells[row];
        const lines = pen.wrap(label(one, cell), valueRoom);
        pen.write(lines, CHART_PAD + room - valueRoom, y + 13);
        const missing = cell.number === null;
        traces[i].push(missing ? null : [at(cell.number), y + 9]);
        if (chart.kind === "bar" && !missing) {
          pen.put("rect", {
            x: Math.min(at(0), at(cell.number)), y: y + 2, width: Math.abs(at(cell.number) - at(0)), height: 14,
            fill: CHART_ACCENT, "fill-opacity": CHART_FILLS[i % CHART_FILLS.length], stroke: CHART_ACCENT,
          });
        }
        y += lines.length * CHART_LEADING + 2;
      });
      if (beside) y = Math.max(y, start + named);
      y += 8;
      axis.push([start, beside ? y : y - 8]);
    });
    if (!chart.cropped) axis.forEach(([from, to]) => pen.rule(at(0), from, at(0), to));
    if (chart.kind === "line") traces.forEach((points, i) => pen.trace(i, points));
    return y;
  }

  // Left to right, with every value written under its own item name.
  function drawChartColumns(pen, chart, words) {
    const many = chart.series.length > 1; // tier-limit-keep: 3 묶음이 둘 이상인지 보고 범례를 그린다, 사용량 상한 아님
    const values = chart.series.map((one) => one.cells.map((cell) => cell.text || words.blank));
    const left = CHART_PAD + (many ? 14 : 0);
    const slot = (pen.width - CHART_PAD - left) / chart.names.length;
    if (pen.widest(values.flat()) + 8 > slot || pen.widest(chart.names) > slot * 2) return 0;
    let y = CHART_PAD;
    if (many) {
      chart.series.forEach((one, i) => {
        pen.trace(i, [[CHART_PAD + 4, y + 9], [CHART_PAD + 34, y + 9]]);
        y += pen.write(pen.wrap(one.name, pen.width - CHART_PAD * 2 - 44), CHART_PAD + 44, y + 13);
      });
      y += 8;
    }
    const high = (number) => y + 8 + (1 - chartRatio(chart, number)) * CHART_PLOT;
    const middle = (i) => left + slot * (i + 0.5);
    if (!chart.cropped) pen.rule(left, high(0), pen.width - CHART_PAD, high(0));
    chart.series.forEach((one, i) => pen.trace(i, one.cells.map((cell, at) => (cell.number === null ? null : [middle(at), high(cell.number)]))));
    y += CHART_PLOT + 32;
    y += Math.max(...chart.names.map((name, i) => pen.write(pen.wrap(name, slot - 6), middle(i), y, "middle")));
    values.forEach((texts, i) => {
      if (many) pen.mark(i, CHART_PAD + 4, y - 4);
      texts.forEach((text, at) => pen.write([text], middle(at), y, "middle"));
      y += CHART_LEADING;
    });
    return y;
  }

  // Slices run clockwise from the top in list order; the list carries name, value and share.
  function drawChartPie(pen, chart) {
    const parts = chart.series[0].cells.map((cell) => cell.number / chart.peak);
    const total = parts.reduce((sum, part) => sum + part, 0);
    const share = (part) => {
      const shown = (part / total * 100).toFixed(1);
      return part && shown === "0.0" ? "<0.1%" : part !== total && shown === "100.0" ? ">99.9%" : shown + "%";
    };
    const radius = Math.min(CHART_RADIUS, pen.width / 2 - 40);
    const center = CHART_PAD + radius + 20;
    const spot = (turn, far) => [center + Math.sin(turn * 2 * Math.PI) * far, center - Math.cos(turn * 2 * Math.PI) * far];
    let from = 0;
    parts.forEach((part, i) => {
      const size = part / total;
      const look = { fill: CHART_ACCENT, "fill-opacity": CHART_FILLS[i % CHART_FILLS.length], stroke: "currentColor" };
      if (size === 1) pen.put("circle", Object.assign({ cx: center, cy: center, r: radius }, look));
      else if (size) pen.put("path", Object.assign({ d: `M${center} ${center}L${spot(from, radius).join(" ")}A${radius} ${radius} 0 ${size > 0.5 ? 1 : 0} 1 ${spot(from + size, radius).join(" ")}z` }, look));
      const [x, y] = spot(from + size / 2, radius + 13);
      if (size * 2 * Math.PI * radius > 18) pen.write([String(i + 1)], x, y + 5, "middle");
      from += size;
    });
    const beside = pen.width > radius * 5;
    const left = beside ? center + radius + 36 : CHART_PAD;
    let y = beside ? CHART_PAD : center + radius + 24;
    parts.forEach((part, i) => {
      const line = `${i + 1}. ${chart.names[i]}: ${chart.series[0].cells[i].text} (${share(part)})`;
      y += pen.write(pen.wrap(line, pen.width - CHART_PAD - left), left, y + 13) + 4;
    });
    return Math.max(y, center + radius + 24);
  }

  // Puts the drawing at the top of frame and redraws it when the width changes.
  function attach(frame, chart, words, about) {
    const win = frame.ownerDocument.defaultView;
    const svg = frame.ownerDocument.createElementNS(SVG_NS, "svg");
    const look = { display: "block", width: "100%", role: "img", "font-size": CHART_FONT, "aria-label": about };
    Object.keys(look).forEach((key) => svg.setAttribute(key, look[key]));
    frame.prepend(svg);
    let last = 0;
    const draw = (width) => {
      if (width === last) return;
      last = width;
      svg.replaceChildren();
      const pen = chartPen(svg, width);
      let height = chart.kind === "pie" ? drawChartPie(pen, chart) : chart.kind === "line" ? drawChartColumns(pen, chart, words) : 0;
      if (!height) height = drawChartRows(pen, chart, words);
      svg.setAttribute("height", Math.ceil(height));
      svg.setAttribute("viewBox", `0 0 ${width} ${Math.ceil(height)}`);
    };
    draw(Math.floor(frame.clientWidth) || CHART_PLOT * 3);
    if (!win.ResizeObserver) return;
    new win.ResizeObserver(() => {
      if (frame.clientWidth) draw(Math.floor(frame.clientWidth));
    }).observe(frame);
  }

  root.PadiemA2uiChart = Object.freeze({ attach });
})(globalThis);
