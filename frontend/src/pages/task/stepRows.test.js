import { stepRows } from "./taskWords";

const WORKFLOW = {
  steps: [
    { id: "develop", role: "developer" },
    { id: "merge-approval", role: "_builtin:human_gate", policy: "merge_approval" },
    { id: "merge", role: "_builtin:merge" },
  ],
};
const run = (step, fields = {}) => ({ id: step, workflow_step: step, status: "completed", outcome: "success", started_at: "2026-12-01T10:00:00Z", ...fields });

describe("the steps of a task", () => {
  it("are in the workflow's order where two were recorded at one moment", () => {
    const runs = [
      run("merge", { role_id: "_builtin:merge", agent_backend: "cli" }),
      run("merge-approval", { role_id: "_builtin:human_gate", agent_backend: "human", outcome: "approve" }),
    ];
    const rows = stepRows({ status: "done", runs }, { steps: WORKFLOW.steps.slice(1) });
    expect(rows.map((row) => row.step)).toEqual(["merge-approval", "merge"]);
  });

  it.each([
    ["auto", "Foreman"],
    ["human", "A user"],
  ])("name who will approve by the task's own setting: %s", (value, by) => {
    const task = { status: "in_progress", step_running: true, workflow_current_step: "develop", runs: [], policy: { merge_approval: { value, source: "task_override" } } };
    expect(stepRows(task, WORKFLOW).find((row) => row.step === "merge-approval").by).toBe(by);
  });
});
