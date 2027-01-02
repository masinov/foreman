import { dayHeading, dayOf, formatDay, formatDayTime, formatDuration, formatMoney, formatNear, formatSince, formatTime, formatTokens, formatWhen, humanize, plural, shortSha, formatTook, ordinal } from "./format";

describe("format", () => {
  it("formats amounts, tokens, identifiers and shas", () => {
    expect(formatMoney(1.314)).toBe("$1.31");
    expect(formatMoney(undefined)).toBe("$0.00");
    expect(formatTokens(999_950)).toBe("1M");
    expect(formatTokens(28_500)).toBe("28.5K");
    expect(humanize("merge_approval")).toBe("Merge approval");
    expect(humanize("")).toBe("");
    expect(shortSha("b232eb1aa0")).toBe("b232eb1");
    expect(plural(1, "task")).toBe("1 task");
    expect(plural(2, "task")).toBe("2 tasks");
  });
});

describe("dates and titles", () => {
  it("formats a day, with the year only when it is another year", () => {
    const now = new Date("2026-11-12T12:00:00Z");
    expect(formatDay("2026-11-11T12:00:00Z", now)).toBe("11 Nov");
    expect(formatDay("2025-03-02T12:00:00Z", now)).toBe("2 Mar 2025");
    expect(formatDay(null, now)).toBe("");
    expect(formatDay("not a date", now)).toBe("");
  });

  it("reads today from the clock when it is given none: another year is said, this one is not", () => {
    // The tests' clock is in 2026 whatever the real date is (vitest.setup.js).
    expect(formatDay("2026-11-11T12:00:00Z")).toBe("11 Nov");
    expect(formatDay("2025-11-11T12:00:00Z")).toBe("11 Nov 2025");
    expect(formatDayTime(new Date(2026, 10, 11, 14, 2))).toBe("11 Nov, 14:02");
    expect(formatDayTime(new Date(2025, 10, 11, 14, 2))).toBe("11 Nov 2025, 14:02");
  });

  it("names a day as a heading: today, yesterday, or its weekday, with the year only when it is another year", () => {
    const now = new Date(2026, 11, 26, 9, 0);
    expect(dayHeading(new Date(2026, 11, 26, 0, 1), now)).toBe("Today");
    expect(dayHeading(new Date(2026, 11, 25, 23, 59), now)).toBe("Yesterday");
    expect(dayHeading(new Date(2026, 11, 21, 12, 0), now)).toBe("Monday 21 December");
    expect(dayHeading(new Date(2025, 11, 26, 12, 0), now)).toBe("Friday 26 December 2025");
    expect(dayHeading(new Date(2025, 11, 31, 23, 0), new Date(2026, 0, 1, 1, 0))).toBe("Yesterday");
    expect(dayHeading(null, now)).toBe("");
  });

  it("says when in a list of several days: the time today, the day before it otherwise", () => {
    const now = new Date(2026, 11, 26, 9, 0);
    expect(formatWhen(new Date(2026, 11, 26, 8, 5), now)).toBe("08:05");
    expect(formatWhen(new Date(2026, 11, 25, 23, 59), now)).toBe("Yesterday, 23:59");
    expect(formatWhen(new Date(2026, 11, 21, 12, 0), now)).toBe("21 Dec, 12:00");
    expect(formatWhen("not a date", now)).toBe("");
  });

  it("has one key for each day where the reader is, and none without a date", () => {
    expect(dayOf(new Date(2026, 0, 5, 0, 0))).toBe("2026-01-05");
    expect(dayOf(new Date(2026, 0, 5, 23, 59))).toBe("2026-01-05");
    expect(dayOf(new Date(2026, 0, 6, 0, 0))).toBe("2026-01-06");
    expect(dayOf(null)).toBe("");
    expect(formatTime(null)).toBe("");
  });

  describe("where the clocks change", () => {
    const zone = process.env.TZ;
    afterEach(() => {
      if (zone === undefined) delete process.env.TZ;
      else process.env.TZ = zone;
    });

    it("yesterday is the day before, however many hours it had", async () => {
      process.env.TZ = "Europe/Madrid";
      // The formatters are made when the module is read, in the zone there is then.
      vi.resetModules();
      const { dayHeading } = await import("./format");
      // 25 October 2026 has 25 hours there, 29 March 23.
      expect(dayHeading("2026-10-24T22:30:00Z", new Date("2026-10-26T00:10:00+01:00"))).toBe("Yesterday");
      expect(dayHeading("2026-10-24T21:30:00Z", new Date("2026-10-26T00:10:00+01:00"))).toBe("Saturday 24 October");
      expect(dayHeading("2026-03-28T23:30:00Z", new Date("2026-03-30T00:10:00+02:00"))).toBe("Yesterday");
      expect(dayHeading("2026-03-28T22:30:00Z", new Date("2026-03-30T00:10:00+02:00"))).toBe("Saturday 28 March");
    });
  });
});

describe("formatDuration", () => {
  it("says seconds, then minutes and seconds, then hours and minutes", () => {
    expect(formatDuration(null)).toBe("");
    expect(formatDuration("")).toBe("");
    expect(formatDuration("   ")).toBe("");
    expect(formatDuration(7)).toBe("7 s");
    expect(formatDuration(0.12)).toBe("0.1 s");
    expect(formatDuration(17.2)).toBe("17 s");
    expect(formatDuration(114.24)).toBe("1 min 54 s");
    expect(formatDuration(261.9)).toBe("4 min 22 s");
    expect(formatDuration(840)).toBe("14 min");
    expect(formatDuration(7500)).toBe("2 h 5 min");
    expect(formatDuration(7200)).toBe("2 h");
  });
});

describe("how long ago", () => {
  const now = new Date(2026, 11, 26, 9, 30);

  it("says when something last happened by the clock, the day before or the day", () => {
    expect(formatNear(new Date(2026, 11, 26, 8, 5), now)).toBe("08:05");
    expect(formatNear(new Date(2026, 11, 25, 23, 0), now)).toBe("Yesterday");
    expect(formatNear(new Date(2026, 10, 11, 8, 5), now)).toBe("11 Nov");
  });

  it("says how long something has gone on, and from a day on since when", () => {
    const ago = (minutes) => new Date(now.getTime() - minutes * 60_000);
    expect(formatSince(ago(0), now)).toBe("now");
    expect(formatSince(ago(8), now)).toBe("8 min");
    expect(formatSince(ago(60), now)).toBe("1 h");
    expect(formatSince(ago(72), now)).toBe("1 h 12 min");
    expect(formatSince(ago(24 * 60), now)).toBe("Yesterday");
    expect(formatSince(ago(-3), now)).toBe("now");
    expect(formatSince(null, now)).toBe("");
  });

  it("numbers a place in an order", () => {
    expect([1, 2, 3, 4, 11, 12, 13, 21, 22, 103, 111].map(ordinal)).toEqual(
      ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "103rd", "111th"],
    );
  });

  it("says how long a task took, with seconds only under a minute", () => {
    expect([null, 400, 42_000, 383_000, 4_320_000].map(formatTook)).toEqual(["", "", "42 s", "6 min", "1 h 12 min"]);
  });
});
