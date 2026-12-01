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
];

function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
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

  it("keeps the commit sha in Brought in on one line without shrinking", () => {
    const taskCss = stripComments(stylesheets["./task.css"]);
    const rule = taskCss.match(/\.run-changes__commit\s*>\s*:first-child\s*\{([^}]*)\}/);
    expect(rule).not.toBeNull();
    expect(rule[1]).toContain("flex: none");
    expect(rule[1]).toContain("white-space: nowrap");
  });

  it("has a token stylesheet and stylesheets per area", () => {
    expect(Object.keys(stylesheets)).toEqual(expect.arrayContaining(["./tokens.css", "./base.css", "./shell.css", "./ui.css"]));
    for (const [name, css] of Object.entries(stylesheets)) expect(css.length, `${name} was read`).toBeGreaterThan(0);
  });

  it("keeps colours, sizes and line weights in tokens.css", () => {
    expect(KNOWN_OFFENCES.size).toBe(0);
    const offences = [];
    for (const [file, css] of Object.entries(stylesheets)) {
      if (file === "./tokens.css") continue;
      stripComments(css)
        .split("\n")
        .forEach((line, index) => {
          // A media query cannot read a custom property; tokens.css records the breakpoint.
          if (line.trim().startsWith("@media")) return;
          for (const { name, pattern } of HARD_CODED) {
            if (pattern.test(line) && !KNOWN_OFFENCES.has(`${file} ${line.trim()}`)) {
              offences.push(`${file}:${index + 1} ${name}: ${line.trim()}`);
            }
          }
        });
    }
    expect(offences).toEqual([]);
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
