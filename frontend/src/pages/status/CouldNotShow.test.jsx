import { fireEvent, render, screen } from "@testing-library/react";

import { RouterProvider } from "../../app/router";
import { CouldNotShow } from "./CouldNotShow";

describe("a page whose thing could not be read", () => {
  it("says what happened, tries again and leads out", () => {
    const retry = vi.fn();
    render(
      <RouterProvider>
        <CouldNotShow what="This task" error="Foreman is not answering." onRetry={retry} />
      </RouterProvider>,
    );
    expect(screen.getByRole("heading", { level: 1, name: "This task could not be shown" })).toBeInTheDocument();
    expect(screen.getByText("Foreman is not answering.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to the workspace" })).toHaveAttribute("href", "/dashboard");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalledTimes(1);
  });
});
