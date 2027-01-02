import "@testing-library/jest-dom/vitest";

// jsdom does not implement scrolling; navigation scrolls to the top.
if (typeof window !== "undefined") {
  window.scrollTo = () => {};
}

// The suite runs its files in parallel; on a busy machine a page that needs
// several requests can take longer than Testing Library's default second to
// settle, which showed up as one settings test failing now and then. Waiting
// longer costs nothing when the thing arrives on time.
import { configure } from "@testing-library/react";

configure({ asyncUtilTimeout: 4000 });

// The tests' today is 30 December 2026, whatever the real date is. Pages leave
// the year out of a date in this year, and the fixtures' dates are of 2026:
// read against the real date, "11 Nov" became "11 Nov 2026" on 1 January 2027
// and the tests failed on every branch. Only the date is set. It begins at
// midday and runs on from there, and the timers are the real ones, so waiting
// is as it was.
const RealDate = Date;
const behind = RealDate.now() - new RealDate(2026, 11, 30, 12).getTime();

class TestsDate extends RealDate {
  constructor(...given) {
    super(...(given.length ? given : [TestsDate.now()]));
  }

  static now() {
    return RealDate.now() - behind;
  }
}

globalThis.Date = TestsDate;

// A test that sets its own clock keeps it. `vi.useRealTimers()` after
// `vi.setSystemTime()` leaves the real date behind, so the next test gets this
// one back.
beforeEach(() => {
  if (!vi.getMockedSystemTime()) globalThis.Date = TestsDate;
});
