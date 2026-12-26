import { render } from "@testing-library/react";

import { LinesChanged } from "./LinesChanged";

describe("LinesChanged", () => {
  it.each([
    ["both sides, grouped", 1128, 46, "+1,128 −46"],
    ["only what was added", 30, 0, "+30"],
    ["only what was removed", 0, 12, "−12"],
    ["that nothing was", 0, 0, "+0 −0"],
  ])("says %s", (_name, added, removed, said) => {
    const { container } = render(<LinesChanged added={added} removed={removed} />);
    expect(container.textContent).toBe(said);
  });
});
