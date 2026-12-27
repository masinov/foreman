// Nothing is left over: a class a stylesheet names is one some page writes, and a
// file or a name a module gives away is one another module takes. Tokens are
// checked in rules.test.js.

import { readFileSync } from "node:fs";

const read = (names) => Object.fromEntries(names.map((name) => [name, readFileSync(new URL(name, import.meta.url), "utf8")]));
const isTest = (name) => /\.test\.jsx?$/.test(name) || name.startsWith("../testing/");
const stylesheets = read(Object.keys(import.meta.glob("./*.css")));
const all = read(Object.keys(import.meta.glob("../**/*.{js,jsx}")));
const sources = Object.fromEntries(Object.entries(all).filter(([name]) => !isTest(name)));

/** A script without its comments: a class named only in a remark is not written by anything. */
const bare = (source) => source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[\s;{(])\/\/[^\n]*/g, "$1");
const scripts = Object.fromEntries(Object.entries(sources).map(([name, source]) => [name, bare(source)]));
const code = Object.values(scripts).join("\n");

/** Every class the stylesheets name, once. */
const classes = [
  ...new Set(
    Object.values(stylesheets).flatMap((css) =>
      [...css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/url\([^)]*\)/g, "").matchAll(/\.([a-zA-Z][\w-]*)/g)].map(([, name]) => name),
    ),
  ),
];

/** What the scripts write between quotes: a class that is only a name in the code is not on any page. */
const strings = Object.values(scripts)
  .flatMap((source) => source.match(/"[^"\n]*"|'[^'\n]*'|`[^`]*`/g) ?? [])
  .join("\n");
const word = (text, flags) => new RegExp(`(?<![\\w-])${text}(?![\\w-])`, flags);
/** What a script puts together from a word it has, or the server's (`checks__${tone}`), and with `names("wf-node", { now })`. */
const made = [...new Set([...strings.matchAll(/([a-zA-Z][\w-]*(?:--|-|__))\$\{/g)].map(([, start]) => start))];
const flagged = new Set([...code.matchAll(/names\("([\w-]+)", \{([^}]*)\}/g)].flatMap(([, base, flags]) => [...flags.matchAll(/(\w+)(?=\s*[:,}]|\s*$)/g)].map(([, flag]) => `${base}--${flag}`)));
const written = (name) =>
  word(name).test(strings) || flagged.has(name) || made.some((start) => name.startsWith(start) && word(name.slice(start.length), "i").test(strings));

describe("what nothing uses", () => {
  it("has no rule for a class that no page writes", () => {
    expect(classes.length).toBeGreaterThan(300);
    expect(classes.filter((name) => !written(name))).toEqual([]);
  });

  it("has no file that only a test imports", () => {
    const taken = new Set(
      Object.entries(scripts).flatMap(([name, source]) =>
        [...source.matchAll(/(?:from|import)\s*\(?\s*"(\.[^"]+)"/g)].map(([, path]) => new URL(path, new URL(name, "file:///src/styles/")).pathname),
      ),
    );
    const address = (name) => new URL(name, "file:///src/styles/").pathname;
    const files = Object.keys(sources).filter((name) => !/\/main\.jsx$/.test(name));
    expect(files.filter((name) => !taken.has(address(name)) && !taken.has(address(name).replace(/\.jsx?$/, "")))).toEqual([]);
    expect(Object.keys(stylesheets).filter((name) => !taken.has(address(name)))).toEqual([]);
  });

  it("has no name that is given away and read nowhere, not in its own file or a test either", () => {
    const tested = Object.entries(all).filter(([name]) => isTest(name)).map(([, source]) => source).join("\n");
    const uses = (name) => [...code.matchAll(new RegExp(word(name).source, "g"))].length;
    const unread = Object.entries(scripts).flatMap(([file, source]) =>
      [...source.matchAll(/export (?:async )?(?:const|function|class) (\w+)/g)].filter(([, name]) => uses(name) < 2 && !word(name).test(tested)).map(([, name]) => `${file} ${name}`),
    );
    expect(unread).toEqual([]);
  });
});
