import { commandsWords, visitName } from "./timelineWords";

describe("the timeline's words", () => {
  it("names a visit by its step, and says which time it was from the second on", () => {
    expect(visitName({ step: "merge_approval", visit: 1 })).toBe("Merge approval");
    expect(visitName({ step: "test", visit: 2 })).toBe("Test, second time");
  });

  it("says how many commands there were and how they ended, one with no result apart", () => {
    expect(commandsWords("the review ran", [true, true])).toBe("2 commands the review ran, all passed");
    expect(commandsWords("the review ran", [true, false, null])).toBe(
      "3 commands the review ran: 1 passed, 1 did not, 1 with no result on record",
    );
  });
});
