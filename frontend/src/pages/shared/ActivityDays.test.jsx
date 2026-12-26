import React from "react";
import { render, screen, within } from "@testing-library/react";

const zone = process.env.TZ;

/** The component as it is read where the clock is `timeZone`'s: the formatters take the zone when they are made. */
async function daysIn(timeZone) {
  process.env.TZ = timeZone;
  vi.resetModules();
  const { ActivityDays } = await import("./ActivityTable");
  return ActivityDays;
}

const describeItem = (at) => ({ at, subject: { title: "Worker" }, event: { word: "Paused" } });

/** Each day's heading with its rows' times. */
const shown = () =>
  screen.getAllByRole("table").map((table) => [
    within(table.closest("section")).getByRole("heading", { level: 2 }).textContent,
    within(table).getAllByRole("row").slice(1).map((row) => within(row).getAllByRole("cell")[0].textContent),
  ]);

describe("an activity list by day", () => {
  afterEach(() => {
    vi.useRealTimers();
    if (zone === undefined) delete process.env.TZ;
    else process.env.TZ = zone;
  });

  // The same four moments, and the same now, 24 December 07:30 UTC.
  const moments = ["2026-12-23T23:00:00Z", "2026-12-23T16:30:00Z", "2026-12-23T04:00:00Z", "2026-12-22T04:00:00Z"];

  it.each([
    ["America/Los_Angeles", [["Today", ["15:00", "08:30"]], ["Yesterday", ["20:00"]], ["Monday 21 December", ["20:00"]]]],
    ["Asia/Tokyo", [["Today", ["08:00", "01:30"]], ["Yesterday", ["13:00"]], ["Tuesday 22 December", ["13:00"]]]],
    ["UTC", [["Yesterday", ["23:00", "16:30", "04:00"]], ["Tuesday 22 December", ["04:00"]]]],
  ])("is grouped by the days of the reader's time zone: %s", async (timeZone, days) => {
    const ActivityDays = await daysIn(timeZone);
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-24T07:30:00Z") });
    render(<ActivityDays caption="Activity" items={moments} describe={describeItem} rowKey={(at) => at} />);
    expect(shown()).toEqual(days);
  });

  it("has one section for a day, also where an item of it comes late", async () => {
    const ActivityDays = await daysIn("UTC");
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-24T07:30:00Z") });
    const late = ["2026-12-23T23:00:00Z", "2026-12-22T04:00:00Z", "2026-12-23T04:00:00Z"];
    render(<ActivityDays caption="Activity" items={late} describe={describeItem} rowKey={(at) => at} />);
    expect(shown()).toEqual([["Yesterday", ["23:00", "04:00"]], ["Tuesday 22 December", ["04:00"]]]);
  });

  it("has the rows without a date under a heading that says so", async () => {
    const ActivityDays = await daysIn("UTC");
    render(<ActivityDays caption="Activity" items={[null]} describe={describeItem} rowKey={() => "none"} />);
    expect(shown()).toEqual([["Time not on record", [""]]]);
  });
});
