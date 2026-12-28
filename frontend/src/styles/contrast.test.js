// Text is read at 4.5 to 1 or better on every ground it stands on (WCAG AA),
// computed from the values in tokens.css (ADR-0020, docs/design/look/README.md).

import { readFileSync } from "node:fs";

const read = (name) => readFileSync(new URL(name, import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const tokens = Object.fromEntries([...read("./tokens.css").matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)].map(([, name, value]) => [name, value.trim()]));

/** `[r, g, b, alpha]` of a token, following var() to the end. */
function colour(name) {
  const value = tokens[name];
  if (value === undefined) throw new Error(`tokens.css has no ${name}`);
  const other = value.match(/^var\((--[\w-]+)\)$/);
  if (other) return colour(other[1]);
  const hex = value.match(/^#([0-9a-f]{6})$/i);
  if (hex) return [...[0, 2, 4].map((at) => parseInt(hex[1].slice(at, at + 2), 16)), 1];
  const parts = value.match(/^rgba?\(([^)]+)\)$/);
  if (parts) {
    const [r, g, b, a = "1"] = parts[1].split(/[\s,/]+/).filter(Boolean);
    return [Number(r), Number(g), Number(b), a.endsWith("%") ? parseFloat(a) / 100 : Number(a)];
  }
  throw new Error(`${name} is not a colour this test can read: ${value}`);
}

const over = ([r, g, b, a], under) => [r, g, b].map((channel, at) => channel * a + under[at] * (1 - a));

function luminance(rgb) {
  const [r, g, b] = rgb.map((channel) => {
    const share = channel / 255;
    return share <= 0.04045 ? share / 12.92 : ((share + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(text, ground) {
  const [light, dark] = [luminance(text), luminance(ground)].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}

const on = (text, ground) => contrast(over(colour(text), ground), ground);
const solid = (name) => over(colour(name), [0, 0, 0]);

const PAGE = solid("--color-ground");
/** Every ground words stand on: the solid ones, and the row's shades over the page and over what is raised. */
const GROUNDS = {
  ground: PAGE,
  frame: solid("--color-frame"),
  band: solid("--color-band"),
  search: solid("--color-search"),
  raised: solid("--color-raised"),
  field: solid("--color-field"),
  popover: solid("--color-popover"),
  code: over(colour("--color-code"), PAGE),
  "an ordinary button under the pointer": solid("--color-ordinary-hover"),
  "hover on frame": over(colour("--color-hover"), solid("--color-frame")),
  "selected on frame": over(colour("--color-selected"), solid("--color-frame")),
  "hover on ground": over(colour("--color-hover"), PAGE),
  "selected on ground": over(colour("--color-selected"), PAGE),
  "hover on popover": over(colour("--color-hover"), solid("--color-popover")),
  "selected on popover": over(colour("--color-selected"), solid("--color-popover")),
};
const EVERYWHERE = ["--color-text", "--color-text-secondary", "--color-attention", "--color-running", "--color-danger", "--color-added"];
/** Quiet text is too dark for the two lighter grounds: there it is the secondary grey (the rule below). */
const QUIET_ON = ["ground", "frame", "band", "search", "raised", "field", "hover on frame", "hover on ground"];

describe("contrast", () => {
  it("computes the known extremes", () => {
    expect(contrast([255, 255, 255], [0, 0, 0])).toBeCloseTo(21, 5);
    expect(contrast([119, 119, 119], [255, 255, 255])).toBeCloseTo(4.48, 2);
  });

  it.each(EVERYWHERE.flatMap((text) => Object.keys(GROUNDS).map((ground) => [text, ground])))("%s on %s is at least 4.5 to 1", (text, ground) => {
    expect(on(text, GROUNDS[ground])).toBeGreaterThanOrEqual(4.5);
  });

  it.each(QUIET_ON)("quiet text on %s is at least 4.5 to 1", (ground) => {
    expect(on("--color-text-quiet", GROUNDS[ground])).toBeGreaterThanOrEqual(4.5);
  });

  it.each(["--color-primary", "--color-primary-hover", "--color-danger", "--color-danger-hover"])("the words on a button filled with %s are at least 4.5 to 1", (ground) => {
    expect(on("--color-on-primary", solid(ground))).toBeGreaterThanOrEqual(4.5);
  });

  it.each(["--color-added-ground", "--color-removed-ground"])("a diff's lines and their numbers on %s are at least 4.5 to 1", (name) => {
    const ground = over(colour(name), PAGE);
    expect(on("--color-text", ground)).toBeGreaterThanOrEqual(4.5);
    // The numbers are secondary there, because quiet is not enough.
    expect(on("--color-text-secondary", ground)).toBeGreaterThanOrEqual(4.5);
    expect(on("--color-text-quiet", ground)).toBeLessThan(4.5);
    const kind = name === "--color-added-ground" ? "add" : "del";
    expect(read("./task.css")).toMatch(new RegExp(`\\.diff__line--${kind} > \\.diff__number[^{]*\\{\\s*color: var\\(--color-text-secondary\\)`));
  });

  it("a page has its three grounds apart: the frame, its own and the band", () => {
    const [frame, page, band] = ["--color-frame", "--color-ground", "--color-band"].map((name) => luminance(solid(name)));
    expect(frame).toBeLessThan(page);
    expect(page).toBeLessThan(band);
  });

  it("quiet text turns secondary wherever a rule sets one of the lighter grounds", () => {
    const missing = [];
    let found = 0;
    for (const file of Object.keys(import.meta.glob("./*.css")).filter((name) => name !== "./tokens.css")) {
      for (const [, selector, body] of read(file).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        if (!/background(?:-color)?:[^;]*var\(--color-(?:popover|selected)\)/.test(body)) continue;
        found += 1;
        if (!body.includes("--color-text-quiet: var(--color-text-secondary)")) missing.push(`${file} ${selector.trim()}`);
      }
    }
    expect(found).toBeGreaterThan(0);
    expect(missing).toEqual([]);
  });
});
