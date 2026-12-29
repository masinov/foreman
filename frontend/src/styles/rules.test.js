// The design rules ADR-0020 makes checkable: colours, sizes, radii and line
// weights live only in tokens.css, and pages do not fetch on their own.

import { readFileSync } from "node:fs";

// The stylesheets' text, read from disk: under the test runner a `?raw` import
// of a stylesheet is an empty string (CSS is not processed in tests), so the
// rules below checked nothing until 2026-11-30.
const stylesheets = Object.fromEntries(
  Object.keys(import.meta.glob("./*.css")).map((name) => [name, readFileSync(new URL(name, import.meta.url), "utf8")]),
);
const sources = import.meta.glob(["../app/**/*.{js,jsx}", "../ui/**/*.{js,jsx}", "../pages/**/*.{js,jsx}"], {
  query: "?raw",
  import: "default",
  eager: true,
});

const HARD_CODED = [
  { name: "hex colour", pattern: /#[0-9a-fA-F]{3,8}\b/ },
  { name: "colour function", pattern: /\b(?:rgba?|hsla?)\(/ },
  { name: "pixel size", pattern: /\d(?:\.\d+)?px\b/ },
  { name: "rem or em size", pattern: /\d(?:\.\d+)?r?em\b/ },
  { name: "size in characters or print units", pattern: /\d(?:ch|ex|pt|cm|mm|in)\b/ },
  // The whole window (100vh, 100vw) is a fact of the page, not a size somebody chose.
  { name: "share of the window", pattern: /(?<!\b100|\d)\b(?!100[dsl]?v[hw])\d+(?:\.\d+)?[dsl]?v(?:h|w|min|max)\b/ },
  { name: "named colour", pattern: /:[^;]*(?<![\w-])(?:white|black|red|blue|green|gold|orange|yellow|gr[ae]y|silver|purple)(?![\w-])/ },
  { name: "font weight", pattern: /font-weight:\s*(?:\d|bold|normal|lighter)/ },
  { name: "line weight", pattern: /(?:border|outline)[\w-]*:[^;]*(?<![\w-])(?:thin|medium|thick)(?![\w-])|stroke-width:\s*[\d.]/ },
  // A full circle is a shape; every other corner has a token.
  { name: "radius", pattern: /radius:(?!\s*50%)[^;]*\d%/ },
];

/** What describes a font file is not a style: its weights and characters are the file's own. */
const NOT_STYLES = new Set(["./tokens.css", "./fonts.css"]);
const allCss = () => Object.values(stylesheets).map(stripComments).join("\n");

function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
}

/** Whether a colour is between red and green, the way of orange and yellow, and not a grey. */
function isWarm([r, g, b]) {
  const [most, least] = [Math.max(r, g, b), Math.min(r, g, b)];
  if (most - least < 24) return false;
  const hue = most === r ? ((g - b) / (most - least)) * 60 : most === g ? 120 + ((b - r) / (most - least)) * 60 : 240 + ((r - g) / (most - least)) * 60;
  return hue >= 15 && hue <= 75;
}

// Sizes written before this check read stylesheets have all moved into
// tokens.css (FOR-157); keep this list empty.
const KNOWN_OFFENCES = new Set();

describe("design rules", () => {
  it("styles a button written as a row link like a link, not like the browser's button", () => {
    // Rests on's "See what changed" and "Mark as read" showed as grey browser
    // buttons (owner, 2026-11-30): .row-link only set a hover colour.
    const ui = stripComments(stylesheets["./ui.css"]);
    const rule = ui.match(/button\.row-link\s*\{([^}]*)\}/);
    expect(rule).not.toBeNull();
    for (const declaration of ["padding: 0", "border: 0", "background: none", "font: inherit"]) {
      expect(rule[1]).toContain(declaration);
    }
    const buttons = Object.entries(sources).filter(([, text]) => /<button[^>]*className="[^"]*\brow-link\b/.test(text));
    expect(buttons.length).toBeGreaterThan(0);
  });

  it("draws a radio button of an unanswered question empty", () => {
    // A browser calls each radio of a group with none chosen "indeterminate",
    // and they were drawn filled, with a dash (FOR-F425).
    const ui = stripComments(stylesheets["./ui.css"]);
    const drawn = ui.match(/[^\s,{}]*:indeterminate[^\s,{]*/g);
    expect(drawn.length).toBeGreaterThan(0);
    for (const selector of drawn) expect(selector).toContain(":not(.checkbox--radio)");
  });

  it("keeps the commit sha in Brought in on one line without shrinking", () => {
    const taskCss = stripComments(stylesheets["./task.css"]);
    const rule = taskCss.match(/\.run-changes__commit\s*>\s*:first-child\s*\{([^}]*)\}/);
    expect(rule).not.toBeNull();
    expect(rule[1]).toContain("flex: none");
    expect(rule[1]).toContain("white-space: nowrap");
  });

  it("leaves the page's scrollbar to the browser, and keeps no room for one it does not need", () => {
    const base = stripComments(stylesheets["./base.css"]);
    expect(base).not.toMatch(/scrollbar-width: none|::-webkit-scrollbar\s*\{[^}]*display: none/);
    expect(base).not.toContain("scrollbar-gutter");
    expect(base).toMatch(/\n::-webkit-scrollbar\s*\{[^}]*width: var\(--scrollbar-size\)/);
  });

  it("writes what cannot be undone in red in a menu, its icon in the others' grey", () => {
    const danger = [...stripComments(stylesheets["./ui.css"]).matchAll(/([^{}]*\.menu__item--danger[^{}]*)\{([^}]*)\}/g)];
    expect(danger.map(([, selector]) => selector.trim())).toEqual([".menu__item--danger"]);
    expect(danger[0][2]).toContain("var(--color-danger)");
  });

  it("has a token stylesheet and stylesheets per area", () => {
    expect(Object.keys(stylesheets)).toEqual(expect.arrayContaining(["./tokens.css", "./base.css", "./shell.css", "./ui.css"]));
    for (const [name, css] of Object.entries(stylesheets)) expect(css.length, `${name} was read`).toBeGreaterThan(0);
  });

  it("has no orange, amber or yellow, in a style, an icon, a picture or a graph", () => {
    // What waits for a person is said by a white number and the lightest block (owner, 2026-12-29).
    const drawings = Object.keys(import.meta.glob(["../patterns/*.svg"])).map((name) => [name, readFileSync(new URL(name, import.meta.url), "utf8")]);
    expect(drawings).toHaveLength(3);
    const found = [];
    let seen = 0;
    for (const [name, text] of [...Object.entries(stylesheets), ...Object.entries(sources), ...drawings]) {
      const written = stripComments(text);
      for (const [, hex] of written.matchAll(/(?:#|%23)([0-9a-f]{6}|[0-9a-f]{3})\b/gi)) {
        const [r, g, b] = (hex.length === 3 ? [...hex].map((digit) => digit + digit) : [hex.slice(0, 2), hex.slice(2, 4), hex.slice(4)]).map((part) => parseInt(part, 16));
        seen += 1;
        if (isWarm([r, g, b])) found.push(`${name} #${hex}`);
      }
      for (const [, r, g, b] of written.matchAll(/rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/g)) {
        seen += 1;
        if (isWarm([r, g, b].map(Number))) found.push(`${name} rgb(${r} ${g} ${b})`);
      }
      for (const [word] of written.matchAll(/(?<![\w-])(?:orange|amber|yellow|gold)(?![\w-])/gi)) found.push(`${name} ${word}`);
    }
    expect(seen).toBeGreaterThan(30);
    expect(found).toEqual([]);
    // The colour that was there until now is one of them, and the red and the green are not.
    expect(isWarm([0xf0, 0xb4, 0x5a])).toBe(true);
    expect(isWarm([0xef, 0x7b, 0x7b])).toBe(false);
    expect(isWarm([0x58, 0xb9, 0x8a])).toBe(false);
  });

  it("keeps colours, sizes and line weights in tokens.css", () => {
    expect(KNOWN_OFFENCES.size).toBe(0);
    const offences = [];
    for (const [file, css] of Object.entries(stylesheets)) {
      if (NOT_STYLES.has(file)) continue;
      stripComments(css)
        .split("\n")
        .forEach((line, index) => {
          // A media or container query cannot read a custom property; tokens.css records the breakpoint.
          if (/^@(media|container)\b/.test(line.trim())) return;
          for (const { name, pattern } of HARD_CODED) {
            if (pattern.test(line) && !KNOWN_OFFENCES.has(`${file} ${line.trim()}`)) {
              offences.push(`${file}:${index + 1} ${name}: ${line.trim()}`);
            }
          }
        });
    }
    expect(offences).toEqual([]);
  });

  it("has no token that nothing reads, and reads none that is not there", () => {
    const css = allCss();
    const scripts = Object.entries(sources)
      .filter(([file]) => !/\.test\.jsx?$/.test(file))
      .map(([, source]) => source)
      .join("\n");
    const tokens = [...new Set([...stripComments(stylesheets["./tokens.css"]).matchAll(/(--[\w-]+)\s*:/g)].map(([, name]) => name))];
    const read = new Set([...`${css}\n${scripts}`.matchAll(/var\((--[\w-]+)/g)].map(([, name]) => name));
    // A media query cannot read a token: the breakpoints are a record, held by the next test.
    expect(tokens.filter((name) => !name.startsWith("--breakpoint-") && !read.has(name))).toEqual([]);
    const set = new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map(([, name]) => name));
    for (const [, name] of scripts.matchAll(/setProperty\(\s*"(--[\w-]+)"/g)) set.add(name);
    expect([...read].filter((name) => !set.has(name))).toEqual([]);
  });

  it("records every width a page changes at, and no other", () => {
    const recorded = [...stylesheets["./tokens.css"].matchAll(/--breakpoint-[\w-]+:\s*(\d+)px/g)].map(([, width]) => Number(width));
    const queries = `${allCss()}\n${sources["../app/frame.js"]}`;
    // From 761px is the other side of up to 760px.
    const used = [...queries.matchAll(/\((max|min)-width:\s*(\d+)px\)/g)].map(([, side, width]) => Number(width) - (side === "min" ? 1 : 0));
    expect([...new Set(used)].sort()).toEqual([...recorded].sort());
  });

  it("keeps the wordmark: Fraunces 600 at 18px, the only text in it", () => {
    const tokens = stripComments(stylesheets["./tokens.css"]);
    const value = (name) => tokens.match(new RegExp(`${name}:\\s*([^;]+);`))?.[1];
    expect(value("--logo-size")).toBe("18px");
    expect(value("--font-weight-strong")).toBe("600");
    expect(value("--font-logo")).toMatch(/^"?Fraunces/);
    const css = allCss();
    const logo = css.match(/\n\.logo\s*\{([^}]*)\}/)[1];
    expect(logo).toContain("font-family: var(--font-logo)");
    expect(logo).toContain("font-size: var(--logo-size)");
    expect(logo).toContain("font-weight: var(--font-weight-strong)");
    expect(css.match(/font-family: var\(--font-logo\)/g)).toHaveLength(1);
  });

  it("keeps inline styles out of components", () => {
    const offences = Object.entries(sources)
      .filter(([file]) => !/\.test\.jsx?$/.test(file))
      .filter(([, source]) => /\bstyle=\{/.test(source) || /#[0-9a-fA-F]{6}\b/.test(source))
      .map(([file]) => file);
    expect(offences).toEqual([]);
  });

  it("has pages load data through api/, never fetch directly", () => {
    const offences = Object.entries(sources)
      .filter(([file]) => file.startsWith("../pages/") || file.startsWith("../ui/"))
      .filter(([, source]) => /\bfetch\s*\(/.test(source))
      .map(([file]) => file);
    expect(offences).toEqual([]);
  });
});
