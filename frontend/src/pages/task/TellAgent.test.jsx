import { fireEvent, render, screen } from "@testing-library/react";

import { ApiProvider } from "../../api/ApiProvider";
import { createFakeFetch, testClient } from "../../testing/fakeApi";
import { ToastProvider } from "../../ui/Toast";
import { clearDrafts, TellAgent } from "./TellAgent";

function view(task) {
  return (
    <ApiProvider client={testClient(createFakeFetch({ "POST /api/v1/tasks/task-a/messages": { message: "Recorded." } }))}>
      <ToastProvider>
        <TellAgent task={task} running={null} />
      </ToastProvider>
    </ApiProvider>
  );
}

const field = () => screen.getByRole("textbox", { name: /Tell the agent/ });

describe("a draft for the agent", () => {
  beforeEach(clearDrafts);

  it("is kept for its task while another task is shown, and is there again on return", () => {
    const { rerender } = render(view({ id: "task-a" }));
    fireEvent.change(field(), { target: { value: "Use the new helper." } });
    rerender(view({ id: "task-b" }));
    expect(field()).toHaveValue("");
    fireEvent.change(field(), { target: { value: "Different note." } });
    rerender(view({ id: "task-a" }));
    expect(field()).toHaveValue("Use the new helper.");
    rerender(view({ id: "task-b" }));
    expect(field()).toHaveValue("Different note.");
  });

  it("is kept when the page is left and opened again", () => {
    const first = render(view({ id: "task-a" }));
    fireEvent.change(field(), { target: { value: "Keep me." } });
    first.unmount();
    render(view({ id: "task-a" }));
    expect(field()).toHaveValue("Keep me.");
  });

  it("is gone once it is sent", async () => {
    const { rerender } = render(view({ id: "task-a" }));
    fireEvent.change(field(), { target: { value: "Send me." } });
    fireEvent.click(screen.getByRole("button", { name: "Save for next step" }));
    await screen.findByText("Recorded.");
    expect(field()).toHaveValue("");
    rerender(view({ id: "task-b" }));
    rerender(view({ id: "task-a" }));
    expect(field()).toHaveValue("");
  });
});
