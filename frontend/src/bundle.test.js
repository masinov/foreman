// @vitest-environment node

// Foreman's pages load nothing from another host: what a page needs, its fonts
// too, Foreman serves (ADR-0020, docs/design/look/README.md). This builds the
// bundle as `foreman dashboard` does and reads what comes out.

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { build } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));

/** Addresses in a script that name something and are never fetched: XML names, and React's page about its error codes. */
const NAMES = [/^http:\/\/www\.w3\.org\//, /^https:\/\/reactjs\.org\/docs\/error-decoder\.html/, /^https:\/\/react\.dev\//];

let files;
const named = (end) => Object.keys(files).filter((name) => name.endsWith(end));
const text = (name) => {
  const file = files[name];
  return file.type === "chunk" ? file.code : Buffer.from(file.source).toString("utf8");
};

/** Every address in a text that leaves this host: with a scheme, or beginning with two slashes in an attribute or url(). */
export function elsewhere(source) {
  const whole = source.match(/\b(?:https?|wss?):\/\/[^\s"'`)<>\\]+/gi) ?? [];
  const bare = [...source.matchAll(/(?:(?:src|href)\s*=\s*["']?|url\(\s*["']?|@import\s*["'])(\/\/[^\s"')>]+)/gi)].map(([, address]) => address);
  return [...whole, ...bare].filter((address) => !NAMES.some((name) => name.test(address)));
}

beforeAll(async () => {
  // The runner's own mode would bundle React's development build, which is not what is served.
  vi.stubEnv("NODE_ENV", "production");
  const { output } = await build({ root, mode: "production", configFile: `${root}/vite.config.js`, logLevel: "error", build: { write: false } });
  vi.unstubAllEnvs();
  files = Object.fromEntries(output.map((file) => [file.fileName, file]));
}, 60_000);

describe("the built bundle", () => {
  it("is caught when it names another host", () => {
    expect(elsewhere('<link href="https://fonts.googleapis.com/css2?family=Inter" rel="stylesheet">')).toEqual(["https://fonts.googleapis.com/css2?family=Inter"]);
    expect(elsewhere('<script src="//cdn.example/x.js"></script>')).toEqual(["//cdn.example/x.js"]);
    expect(elsewhere("@font-face{src:url(//cdn.example/x.woff2)}")).toEqual(["//cdn.example/x.woff2"]);
    expect(elsewhere('xmlns="http://www.w3.org/2000/svg"')).toEqual([]);
  });

  it("loads no font, style or script from another host", () => {
    expect(named(".js").length).toBeGreaterThan(0);
    expect(named(".css").length).toBeGreaterThan(0);
    const found = ["index.html", ...named(".css"), ...named(".js")].flatMap((name) => elsewhere(text(name)).map((address) => `${name}: ${address}`));
    expect(found).toEqual([]);
  });

  it("carries every font it names, with its licence", () => {
    const css = named(".css").map(text).join("\n");
    const fonts = [...css.matchAll(/url\(\s*["']?([^"')]+\.woff2)/g)].map(([, address]) => address);
    // Three faces, each as latin and latin-ext.
    expect(new Set(fonts).size).toBe(6);
    for (const address of fonts) {
      expect(address).toMatch(/^\/assets\//);
      expect(Object.keys(files)).toContain(address.slice(1));
    }
    for (const face of ["hanken-grotesk", "geist-mono", "fraunces"]) {
      expect(text(`assets/${face}-OFL.txt`)).toContain("SIL OPEN FONT LICENSE");
    }
  });

  it("carries the frame's pattern as files of its own, as the design has them", () => {
    const css = named(".css").map(text).join("\n");
    const drawn = [...css.matchAll(/url\(\s*["']?([^"')]+\.svg)/g)].map(([, address]) => address);
    expect(new Set(drawn).size).toBe(3);
    for (const name of ["arcs-bar", "arcs-header", "arcs-sign-in"]) {
      const address = drawn.find((entry) => entry.startsWith(`/assets/${name}-`));
      expect(address, name).toBeDefined();
      expect(text(address.slice(1))).toBe(readFileSync(`${root}/../docs/design/look/${name}.svg`, "utf8"));
    }
  });

  it("shows text at once in another face while a font is on its way, and asks early for the two faces above the fold", () => {
    const css = named(".css").map(text).join("\n");
    const faces = css.match(/@font-face\s*\{[^}]*\}/g);
    expect(faces).toHaveLength(6);
    for (const face of faces) expect(face).toMatch(/font-display:\s*swap/);
    const preloaded = [...text("index.html").matchAll(/<link[^>]*rel="preload"[^>]*href="([^"]+)"/g)].map(([, address]) => address);
    expect(preloaded).toEqual([expect.stringMatching(/^\/assets\/hanken-grotesk-latin-[\w-]+\.woff2$/), expect.stringMatching(/^\/assets\/fraunces-latin-[\w-]+\.woff2$/)]);
    for (const address of preloaded) expect(Object.keys(files)).toContain(address.slice(1));
  });

  it("keeps the tab icon: the wordmark's F, drawn, in the page itself", () => {
    const icon = text("index.html").match(/<link rel="icon"[^>]*href="([^"]+)"/)[1];
    expect(icon).toMatch(/^data:image\/svg\+xml,/);
    expect(icon).toContain("M9.96 2.31Q10.28 2.31 10.49 2.23");
  });
});
