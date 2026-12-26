import { DEVELOPMENT, LIGHT, PLANNED } from "../../testing/settingsFixture";
import { move, storyEntries, visit } from "../../testing/timelineFixture";
import { CONDITIONAL, SPRINT_CHECKED } from "../../testing/workflowFixture";
import { timelineRows } from "../task/timelineWords";
import { drawingOf, leavesOn, mergeRequirements, overWords, pathOf, stepBy, stepPathWords } from "./drawingWords";
import { layoutWorkflow, textBox } from "./layout";

const numbers = (path) => (path.match(/-?\d+(?:\.\d+)?/g) ?? []).map(Number);
const points = (path) => numbers(path).reduce((all, value, index) => (index % 2 ? [...all.slice(0, -1), [all.at(-1)[0], value]] : [...all, [value]]), []);

/** Whether a straight piece of an edge runs through a step's box, its border apart. */
function crosses([[x1, y1], [x2, y2]], box) {
  const inside = 2;
  return (
    Math.max(x1, x2) > box.x + inside &&
    Math.min(x1, x2) < box.x + box.width - inside &&
    Math.max(y1, y2) > box.y + inside &&
    Math.min(y1, y2) < box.y + box.height - inside
  );
}

describe("the layout of a workflow", () => {
  it.each([DEVELOPMENT, LIGHT, PLANNED, CONDITIONAL, SPRINT_CHECKED].map((workflow) => [workflow.id + workflow.steps.length, workflow]))(
    "%s: no step over another, no edge through a step, nothing outside the drawing",
    (_name, workflow) => {
      const { nodes, edges } = drawingOf(workflow);
      const drawing = layoutWorkflow(nodes, edges);
      expect(drawing.nodes).toHaveLength(workflow.steps.length);
      drawing.nodes.forEach((a, index) => {
        expect(a.x).toBeGreaterThanOrEqual(drawing.left);
        expect(a.x + a.width).toBeLessThanOrEqual(drawing.left + drawing.width);
        expect(a.y + a.height).toBeLessThanOrEqual(drawing.height);
        for (const b of drawing.nodes.slice(index + 1)) {
          expect(a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y).toBe(true);
        }
      });
      for (const edge of drawing.edges) {
        const way = points(edge.path);
        way.slice(1).forEach((point, index) => {
          for (const box of drawing.nodes) {
            expect([edge.from, edge.to, box.id, crosses([way[index], point], box)]).toEqual([edge.from, edge.to, box.id, false]);
          }
        });
        for (const line of edge.label) {
          expect(line.y).toBeGreaterThan(0);
          expect(line.y).toBeLessThanOrEqual(drawing.height);
        }
      }
    },
  );
});

describe("the words on a workflow's edges", () => {
  const apart = (a, b) => a.high <= b.low || b.high <= a.low || a.bottom <= b.top || b.bottom <= a.top;
  const drawings = [DEVELOPMENT, LIGHT, PLANNED, CONDITIONAL, SPRINT_CHECKED].map((workflow) => [workflow.id + workflow.steps.length, workflow]);

  // "failed" was printed over the line beside it in sprint_checked's drawing (FOR-F304).
  it.each(drawings)("%s: none over another edge, a step or other words", (_name, workflow) => {
    const { nodes, edges } = drawingOf(workflow);
    const drawing = layoutWorkflow(nodes, edges);
    const words = drawing.edges.flatMap((edge) => edge.label.map((line) => ({ edge, text: line.text, box: textBox(line), anchor: line.anchor })));
    const over = [];
    words.forEach((word, index) => {
      for (const edge of drawing.edges) {
        // The words of a lane stand on their own line, which gives way to them; beside an upright one they do not.
        if (edge === word.edge && word.anchor === "middle") continue;
        const way = points(edge.path);
        way.slice(1).forEach(([x, y], at) => {
          const [fromX, fromY] = way[at];
          const line = { low: Math.min(x, fromX), high: Math.max(x, fromX), top: Math.min(y, fromY), bottom: Math.max(y, fromY) };
          if (!apart(word.box, line)) over.push(`${word.text} over ${edge.from}>${edge.to}`);
        });
      }
      for (const box of drawing.nodes) {
        if (!apart(word.box, { low: box.x, high: box.x + box.width, top: box.y, bottom: box.y + box.height })) over.push(`${word.text} over ${box.id}`);
      }
      for (const other of words.slice(index + 1)) if (!apart(word.box, other.box)) over.push(`${word.text} over ${other.text}`);
    });
    expect(over).toEqual([]);
  });
});

describe("a workflow's drawing in words", () => {
  it("says who or what does each step, and who answers a gate now where that is known", () => {
    expect(CONDITIONAL.steps.map((step) => stepBy(step))).toEqual([
      "Developer",
      "Tests",
      "Security reviewer",
      "Code reviewer",
      "A user or Foreman",
      "Foreman",
      "",
    ]);
    expect(stepBy(CONDITIONAL.steps[4], { merge_approval: "Foreman" })).toBe("Foreman decides");
    expect(SPRINT_CHECKED.steps.map((step) => stepBy(step))).toEqual([
      "The sprint's tasks",
      "Tests",
      "Creates tasks",
      "A user or Foreman",
      "A user decides",
      "Foreman, tag and copies",
    ]);
  });

  it("says each edge's outcome, and a condition apart from it", () => {
    const { edges } = drawingOf(CONDITIONAL);
    const label = (from, to) => edges.find((edge) => edge.from === from && edge.to === to).label;
    expect(label("test", "review")).toEqual([{ text: "passed", condition: false }]);
    expect(label("test", "security_review")).toEqual([{ text: "passed, when it changed files in security", condition: true }]);
  });

  it("says where each end of a step leads, and which is the default beside a condition", () => {
    const test = CONDITIONAL.steps[1];
    expect(leavesOn(CONDITIONAL, test)).toEqual([
      { outcome: "passed", when: "it changed files in security", otherwise: false, to: "Security review", carries: false },
      { outcome: "passed", when: "", otherwise: true, to: "Review", carries: false },
      { outcome: "failed", when: "", otherwise: false, to: "Develop", carries: true },
    ]);
  });

  it("reads a task's path: visits counted, an override and a passed-over step told apart", () => {
    const path = pathOf(timelineRows(storyEntries()));
    expect(path.steps.develop).toMatchObject({ visits: 2, now: null });
    expect(path.steps.security_review).toMatchObject({ visits: 0, passedOver: 1 });
    expect(path.moves["review>merge_approval"]).toEqual({ taken: 1, overrides: 1 });
    expect(stepPathWords(path, "security_review")).toEqual(["passed over: it runs when it changed files in security"]);
    expect(stepPathWords(path, "review")).toEqual(["1 visit", "a person's override moved it on to Merge approval"]);
    expect(stepPathWords(path, "done")).toEqual([]);

    const { edges } = drawingOf(CONDITIONAL, { path });
    const over = edges.find((edge) => edge.from === "review" && edge.to === "merge_approval");
    expect(over).toMatchObject({ taken: true, override: true });
    expect(over.label.map((line) => line.text)).toEqual(["approved", "override"]);
    expect(edges.find((edge) => edge.from === "test" && edge.to === "security_review").taken).toBe(false);
  });

  it("keeps every override of a task that was parked: put at a step, taken off one, left at one, and of no step", () => {
    const byPerson = { made_by: "override", actor: "mia", reason: "why" };
    const path = pathOf(
      timelineRows([
        visit("merge", 1, { move_out: move("merge", null, "blocked") }),
        { kind: "move", ...move(null, null, "waive", byPerson) },
        { kind: "move", ...move(null, "merge", "move", byPerson) },
        visit("merge", 2, { moves: [move("merge", "merge", "waive", byPerson)], move_out: move("merge", null, "cancel", byPerson) }),
        { kind: "move", ...move(null, "review", "unblock", byPerson) },
        // Made at a step after its visit had ended.
        { kind: "move", ...move("test", "test", "waive", byPerson) },
      ]),
    );
    expect(path.steps.merge).toMatchObject({ visits: 2, putHere: 1, takenOff: 1, overrides: 1 });
    expect(path.steps.review).toMatchObject({ visits: 0, putHere: 1 });
    expect(path.steps.test).toMatchObject({ overrides: 1 });
    expect(path.apart).toEqual(["waive"]);
    expect(stepPathWords(path, "merge")).toEqual([
      "2 visits",
      "a person's override put it here",
      "a person's override took it off this step",
      "1 override by a person here",
    ]);
    const over = (id) => overWords(drawingOf(CONDITIONAL, { path }).nodes.find((node) => node.id === id));
    expect([over("merge"), over("review"), over("test"), over("develop")]).toEqual(["3 overrides", "put here by an override", "override here", ""]);
  });

  it("does not take a step's own move from no step, the start, for a person's", () => {
    const path = pathOf(timelineRows([{ kind: "move", ...move(null, "develop", "start") }]));
    expect(path).toEqual({ steps: {}, moves: {}, apart: [] });
  });

  it("draws a person's move between two steps that no route joins", () => {
    const path = { steps: {}, apart: [], moves: { "develop>merge": { taken: 1, overrides: 1 } } };
    const made = drawingOf(CONDITIONAL, { path }).edges.find((edge) => edge.from === "develop" && edge.to === "merge");
    expect(made).toMatchObject({ taken: true, override: true, label: [{ text: "override", condition: true }] });
  });

  it("says what the merge requires, by its declaration, else by the workflow's own steps", () => {
    expect(mergeRequirements(CONDITIONAL).map((row) => [row.fact, row.level])).toEqual([
      ["The tests passed", "engine_ran"],
      ["The code review approved", "agent_said"],
    ]);
    expect(mergeRequirements(DEVELOPMENT).map((row) => row.level)).toEqual(["engine_ran", "agent_said", "agent_said"]);
    expect(mergeRequirements(SPRINT_CHECKED)).toEqual([]);
  });
});
