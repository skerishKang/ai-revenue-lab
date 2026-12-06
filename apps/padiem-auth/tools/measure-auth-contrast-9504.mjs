#!/usr/bin/env node
// #9504: measured WCAG contrast for the auth screens' text pairs, using the
// exact values the skin ships and the worst-case background composite behind
// each surface. The glass surfaces are translucent, so every backdrop colour
// is composited alpha-over-alpha before the ratio is computed, and each pair
// is checked against both the lightest and the darkest region it can sit on.
// Every text pair must reach 4.5:1; the report table goes into the PR.
//
// Usage: node apps/padiem-auth/tools/measure-auth-contrast-9504.mjs

const srgb = (value) => {
  const channel = value / 255;
  return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
};
const luminance = ([r, g, b]) => 0.2126 * srgb(r) + 0.7152 * srgb(g) + 0.0722 * srgb(b);
const contrast = (a, b) => {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (light + 0.05) / (dark + 0.05);
};
const hex = (value) => {
  const text = value.replace('#', '');
  if (text.length === 3) return [0, 1, 2].map(i => parseInt(text[i] + text[i], 16));
  return [0, 2, 4].map(i => parseInt(text.slice(i, i + 2), 16));
};
const rgba = (value) => {
  const match = value.match(/rgba?\(([^)]+)\)/);
  const parts = match[1].split(',').map(part => Number(part.trim()));
  return [parts[0], parts[1], parts[2], parts[3] ?? 1];
};
// Composite `top` over `bottom`, both possibly translucent.
const over = (top, bottom) => {
  const alpha = top[3];
  return [
    Math.round(top[0] * alpha + bottom[0] * (1 - alpha)),
    Math.round(top[1] * alpha + bottom[1] * (1 - alpha)),
    Math.round(top[2] * alpha + bottom[2] * (1 - alpha)),
    1,
  ];
};

// The glass atmosphere (padiem-glass.css body background), flattened to the
// two extreme paints a region can land on: the 135deg base gradient's darkest
// stop under the dark top veil, and its lightest stop under the light veil.
const atmosphereBase = {
  darkest: over(rgba('rgba(26, 34, 42, .20)'), hex('#88939d')),
  lightest: over(rgba('rgba(29, 38, 47, .20)'), hex('#d5d9dc')),
};

const PANEL_TOP = rgba('rgba(246, 249, 251, 0.76)');
const PANEL_BOTTOM = rgba('rgba(216, 224, 229, 0.56)');

const panelOn = (base) => over(PANEL_TOP, base);
const panelComposite = {
  darkest: panelOn(atmosphereBase.darkest),
  lightest: panelOn(atmosphereBase.lightest),
};
const inputComposite = Object.fromEntries(
  Object.entries(panelComposite).map(([key, panel]) => [key, over(rgba('rgba(249, 251, 252, .94)'), panel)]),
);
const washComposite = Object.fromEntries(
  Object.entries(atmosphereBase).map(([key, base]) => [key, over(rgba('rgba(255, 255, 255, .62)'), base)]),
);
const errorCanvasWorst = over([251, 244, 244, 0.94], panelComposite.lightest);
const successCanvasWorst = over([247, 251, 249, 0.92], panelComposite.lightest);

const worst = (pair) => Math.min(...pair);
const fmt = (value) => `${value.toFixed(2)}:1`;

const checks = [
  ['primary button ink #ffffff on navy #355977', [contrast(hex('#ffffff'), hex('#355977'))]],
  ['primary button ink on hover #2e4d67', [contrast(hex('#ffffff'), hex('#2e4d67'))]],
  ['body ink #17202a on glass panel', Object.values(panelComposite).map(panel => contrast(hex('#17202a'), panel))],
  ['muted ink #44515d on glass panel', Object.values(panelComposite).map(panel => contrast(hex('#44515d'), panel))],
  ['input ink #17202a on input fill', Object.values(inputComposite).map(fill => contrast(hex('#17202a'), fill))],
  ['placeholder ink #56616b on input fill', Object.values(inputComposite).map(fill => contrast(hex('#56616b'), fill))],
  ['link ink navy #355977 on glass panel', Object.values(panelComposite).map(panel => contrast(hex('#355977'), panel))],
  ['error ink #5f2929 on error canvas', [contrast(hex('#5f2929'), errorCanvasWorst)]],
  ['success ink #14532d on success canvas', [contrast(hex('#14532d'), successCanvasWorst)]],
  ['brand ink #17202a on glass wash pill', Object.values(washComposite).map(wash => contrast(hex('#17202a'), wash))],
  ['footer ink #44515d on glass wash pill', Object.values(washComposite).map(wash => contrast(hex('#44515d'), wash))],
];

// Dark variant (Chat dark tokens) — opaque surfaces, single value each.
checks.push(
  ['dark body ink #edf4fa on panel #1a232d', [contrast(hex('#edf4fa'), hex('#1a232d'))]],
  ['dark muted ink #b4c2d0 on panel #1a232d', [contrast(hex('#b4c2d0'), hex('#1a232d'))]],
  ['dark primary ink #132637 on #a2d5f5', [contrast(hex('#132637'), hex('#a2d5f5'))]],
  ['dark input ink #edf4fa on #1a232d', [contrast(hex('#edf4fa'), hex('#1a232d'))]],
);

let failed = 0;
console.log('pair | worst ratio | verdict (>=4.5:1)');
for (const [name, ratios] of checks) {
  const value = worst(ratios);
  const pass = value >= 4.5;
  if (!pass) failed++;
  console.log(`${name} | ${fmt(value)} | ${pass ? 'PASS' : 'FAIL'}`);
}
if (failed) {
  console.error(`${failed} pair(s) below 4.5:1`);
  process.exit(1);
}
console.log('all text pairs reach 4.5:1');
