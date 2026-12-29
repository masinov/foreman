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
const BLOCK = solid("--color-block");
const POPOVER = solid("--color-popover");
/** Every ground words stand on: the solid ones, and the shades of a row over a block and over what floats. */
const GROUNDS = {
  page: PAGE,
  block: BLOCK,
  band: solid("--color-band"),
  "what runs": solid("--color-running-ground"),
  field: solid("--color-field"),
  raised: solid("--color-raised"),
  popover: POPOVER,
  frame: solid("--color-frame"),
  "the frame's field": solid("--color-frame-field"),
  "a row under the pointer": over(colour("--color-hover"), BLOCK),
  "a selected row": over(colour("--color-selected"), BLOCK),
  "code on a block": over(colour("--color-code"), BLOCK),
  "needs you": solid("--color-needs"),
  "needs you, its band": solid("--color-needs-band"),
  "an ordinary button under the pointer": solid("--color-raised-hover"),
  "the entry of the bar where one is": solid("--color-frame-selected"),
  "an item of a menu under the pointer": over(colour("--color-hover"), POPOVER),
  "a selected item of a menu": over(colour("--color-selected"), POPOVER),
};
const EVERYWHERE = ["--color-text-strong", "--color-text", "--color-text-secondary", "--color-running", "--color-danger", "--color-added"];
/** Quiet text is too dark for the lighter grounds: there it is the secondary grey (the rule below). */
const QUIET_ON = ["page", "block", "band", "what runs", "field", "raised", "popover", "frame", "the frame's field", "a row under the pointer", "a selected row"];

/** The line of the frame's pattern that is the lightest, whichever file it is in. */
const LINE = Object.keys(import.meta.glob("../patterns/*.svg"))
  .flatMap((name) => [...read(name).matchAll(/stroke="#([0-9a-f]{6})"/gi)].map(([, hex]) => [0, 2, 4].map((at) => parseInt(hex.slice(at, at + 2), 16))))
  .sort((a, b) => luminance(b) - luminance(a))[0];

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
    const ground = over(colour(name), BLOCK);
    expect(on("--color-text", ground)).toBeGreaterThanOrEqual(4.5);
    expect(on("--color-text-quiet", ground)).toBeGreaterThanOrEqual(4.5);
  });

  it.each([
    // Behind the wordmark and the menu the lines are dimmed; what is quiet does not stand there.
    ["--color-arcs-dimmed", ["--color-text-strong", "--color-text", "--color-text-secondary"]],
    // Behind the top bar's words and buttons, at the bar's foot and round the form they are gone.
    ["--color-arcs-gone", ["--color-text-strong", "--color-text", "--color-text-secondary", "--color-text-quiet", "--color-running", "--color-danger"]],
  ])("text on the frame's strongest line under %s is at least 4.5 to 1", (veil, texts) => {
    const ground = over(colour(veil), LINE);
    for (const text of texts) expect(on(text, ground), text).toBeGreaterThanOrEqual(4.5);
  });

  it("the grounds go from dark to light: the page, a block, its band; and Needs you is lighter than any of them", () => {
    const [page, block, band, running, raised, needs, needsBand] = [
      "--color-ground",
      "--color-block",
      "--color-band",
      "--color-running-ground",
      "--color-raised",
      "--color-needs",
      "--color-needs-band",
    ].map((name) => luminance(solid(name)));
    expect(page).toBeLessThan(block);
    expect(block).toBeLessThan(band);
    expect(Math.max(band, running, raised)).toBeLessThan(needs);
    expect(needs).toBeLessThan(needsBand);
  });

  it("only what waits for a person has the lightest ground", () => {
    const users = [];
    for (const file of Object.keys(import.meta.glob("./*.css")).filter((name) => name !== "./tokens.css")) {
      for (const [, selector, body] of read(file).matchAll(/([^{}]+)\{([^{}]*)\}/g)) if (/--color-needs/.test(body)) users.push(selector.trim());
    }
    expect(users).toEqual([".section--needs", ".section.section--needs > .section-heading"]);
  });

  it("quiet text turns secondary wherever a rule sets one of the lighter grounds", () => {
    // These two stand on a block, where quiet is enough (above); a pressed filter's words are the strong ones.
    const onABlock = [".table > tbody > .table__row--selected", '.button[aria-pressed="true"]'];
    const missing = [];
    let found = 0;
    for (const file of Object.keys(import.meta.glob("./*.css")).filter((name) => name !== "./tokens.css")) {
      for (const [, selector, body] of read(file).matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        if (!/background(?:-color)?:[^;]*var\(--color-(?:needs|selected)\)/.test(body)) continue;
        if (onABlock.includes(selector.trim())) continue;
        found += 1;
        if (!body.includes("--color-text-quiet: var(--color-text-secondary)")) missing.push(`${file} ${selector.trim()}`);
      }
    }
    expect(found).toBeGreaterThan(0);
    expect(missing).toEqual([]);
  });
});
