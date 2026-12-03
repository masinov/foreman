import { changesOf, CODECS } from "./settingsForm";

const write = (key, text) => CODECS[key].write(text, { empty: CODECS[key].empty ?? null });

describe("what a number setting says when the number is not allowed", () => {
  it.each(["0", "-1", "-20"])("says 1 or more for %s where a count must be positive", (text) => {
    expect(write("max_step_visits", text)).toEqual({ error: "Enter 1 or more." });
    expect(write("max_autonomous_tasks", text)).toEqual({ error: expect.stringContaining("1 or more") });
  });

  it("still asks for a whole number when what was typed is not one", () => {
    expect(write("max_step_visits", "lots")).toEqual({ error: "Enter a whole number." });
    expect(write("max_step_visits", "2.5")).toEqual({ error: "Enter a whole number." });
    expect(write("max_step_visits", "")).toEqual({ error: "Enter a whole number." });
  });

  it("says 0 or more for a negative number where zero is allowed", () => {
    expect(write("max_live_worktrees", "-1")).toEqual({ error: "Enter 0 or more." });
    expect(write("max_live_worktrees", "0")).toEqual({ value: 0 });
  });

  it("says what a retention period allows", () => {
    expect(write("event_retention_days", "0")).toEqual({ error: "Enter 1 or more days." });
    expect(write("event_retention_days", "-3")).toEqual({ error: "Enter 1 or more days." });
    expect(write("event_retention_days", "abc")).toEqual({ error: "Enter a number of days." });
  });

  it("says what an amount of money or time allows", () => {
    expect(write("cost_limit_per_task_usd", "-1")).toEqual({ error: "Enter 0 or more dollars." });
    expect(write("time_limit_per_task_ms", "-1")).toEqual({ error: "Enter 0 or more minutes." });
  });

  it("sends nothing and names the setting when one is refused", () => {
    const result = changesOf({ max_step_visits: "5" }, { max_step_visits: "-1" });
    expect(result).toEqual({ errors: { max_step_visits: "Enter 1 or more." } });
  });
});
