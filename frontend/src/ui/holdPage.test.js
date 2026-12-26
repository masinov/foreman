import { holdPage } from "./holdPage";

const root = document.documentElement;
const state = () => [document.body.style.overflow, root.style.scrollbarGutter ?? ""];

describe("holdPage", () => {
  beforeEach(() => {
    document.body.style.overflow = "";
    root.style.scrollbarGutter = "";
  });
  afterEach(() => vi.restoreAllMocks());

  it.each([
    ["the first", 0, 1],
    ["the last", 1, 0],
  ])("held twice, waits for both when %s is let go first", (_name, first, second) => {
    document.body.style.overflow = "clip";
    const holds = [holdPage(), holdPage()];
    expect(document.body.style.overflow).toBe("hidden");
    holds[first]();
    expect(document.body.style.overflow).toBe("hidden");
    // Let go twice is let go once: it does not free the other's hold.
    holds[first]();
    expect(document.body.style.overflow).toBe("hidden");
    holds[second]();
    expect(document.body.style.overflow).toBe("clip");
  });

  it("keeps the room of a scrollbar that goes, and only of one there is", () => {
    const width = vi.spyOn(root, "clientWidth", "get").mockReturnValue(window.innerWidth - 15);
    let release = holdPage();
    expect(state()).toEqual(["hidden", "stable"]);
    release();
    expect(state()).toEqual(["", ""]);
    width.mockReturnValue(window.innerWidth);
    release = holdPage();
    expect(state()).toEqual(["hidden", ""]);
    release();
  });
});
