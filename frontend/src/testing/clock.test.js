// The clock every test has (vitest.setup.js): its date is fixed, its timers are real.
const today = () => new Date().toDateString();
const TESTS_TODAY = "Wed Dec 30 2026";

describe("the tests' clock", () => {
  it("is on the same day whatever the real date is, and runs on from there", async () => {
    expect(today()).toBe(TESTS_TODAY);
    expect(new Date(Date.now()).toDateString()).toBe(TESTS_TODAY);
    const before = Date.now();
    await new Promise((resolve) => setTimeout(resolve, 30));
    // A timer may be a millisecond early.
    expect(Date.now() - before).toBeGreaterThanOrEqual(25);
    expect(vi.isFakeTimers()).toBe(false);
  });

  it("changes no date that is given", () => {
    expect(new Date("2031-05-06T07:08:09Z").toISOString()).toBe("2031-05-06T07:08:09.000Z");
    expect(new Date(0).toISOString()).toBe("1970-01-01T00:00:00.000Z");
    expect(new Date(2031, 4, 6).getMonth()).toBe(4);
    expect(new Date()).toBeInstanceOf(Date);
  });

  describe("beside a test's own", () => {
    afterEach(() => vi.useRealTimers());

    it("gives way to fake timers with a date, and comes back after them", () => {
      vi.useFakeTimers({ toFake: ["Date"], now: new Date("2030-02-03T12:00:00Z") });
      expect(today()).toBe("Sun Feb 03 2030");
      vi.useRealTimers();
      expect(today()).toBe(TESTS_TODAY);
    });

    it("gives way to a date set alone", () => {
      vi.setSystemTime(new Date("2030-02-03T12:00:00Z"));
      expect(today()).toBe("Sun Feb 03 2030");
    });

    it("is back in the test after that one", () => {
      expect(today()).toBe(TESTS_TODAY);
    });
  });

  describe("beside one that a whole file sets", () => {
    beforeAll(() => vi.setSystemTime(new Date("2030-02-03T12:00:00Z")));
    afterAll(() => vi.useRealTimers());

    it("gives way in every test of it", () => {
      expect(today()).toBe("Sun Feb 03 2030");
    });
  });
});
