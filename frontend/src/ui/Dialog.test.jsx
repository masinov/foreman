import React, { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";

import { Dialog } from "./Dialog";

function Harness({ onClose = () => {} }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        Open
      </button>
      <Dialog
        open={open}
        title="New sprint"
        description="It joins the end of the queue."
        onClose={() => {
          onClose();
          setOpen(false);
        }}
        footer={
          <>
            <button type="button" onClick={() => setOpen(false)}>
              Cancel
            </button>
            <button type="button">Create</button>
          </>
        }
      >
        <label htmlFor="t">Title</label>
        <input id="t" data-autofocus />
      </Dialog>
    </>
  );
}

describe("Dialog", () => {
  it("is a labelled modal dialog that starts focus on the marked element", () => {
    render(<Harness />);
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    const dialog = screen.getByRole("dialog", { name: "New sprint" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAccessibleDescription("It joins the end of the queue.");
    expect(screen.getByLabelText("Title")).toHaveFocus();
  });

  it("keeps Tab and Shift+Tab inside", () => {
    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    const dialog = screen.getByRole("dialog");
    const close = screen.getByRole("button", { name: "Close" });
    const create = screen.getByRole("button", { name: "Create" });

    create.focus();
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(close).toHaveFocus();
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(create).toHaveFocus();
  });

  it("closes via its Close button and backdrop click, unless non-dismissible or busy", () => {
    const onClose = vi.fn();
    const { rerender } = render(
      <Dialog open title="Doc" onClose={onClose}>
        <p>Body</p>
      </Dialog>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalledTimes(1);

    const backdrop = document.querySelector(".dialog-backdrop");
    fireEvent.mouseDown(backdrop);
    fireEvent.click(backdrop);
    expect(onClose).toHaveBeenCalledTimes(2);

    rerender(
      <Dialog open title="Secret" onClose={onClose} dismissible={false}>
        <p>Token</p>
      </Dialog>,
    );
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    fireEvent.mouseDown(document.querySelector(".dialog-backdrop"));
    fireEvent.click(document.querySelector(".dialog-backdrop"));
    expect(onClose).toHaveBeenCalledTimes(2);

    rerender(
      <Dialog open title="Saving" onClose={onClose} busy>
        <p>Wait</p>
      </Dialog>,
    );
    expect(screen.getByRole("button", { name: "Close" })).toBeDisabled();
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("closes on Escape and gives focus back to what opened it", () => {
    const onClose = vi.fn();
    render(<Harness onClose={onClose} />);
    const opener = screen.getByRole("button", { name: "Open" });
    opener.focus();
    fireEvent.click(opener);
    fireEvent.keyDown(screen.getByLabelText("Title"), { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(opener).toHaveFocus();
  });
});
