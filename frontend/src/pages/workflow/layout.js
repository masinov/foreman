// Where each step and each edge of a workflow's drawing goes
// (docs/design/look/13-workflow.html; docs/design/navigation-draft/10 and 11). Pure: it knows nothing of what a
// step does, only which one a task mostly goes to next.
//
// The steps a task goes through when all goes well stand in one row, from left
// to right. A step beside that row stands above it (a condition leads there) or
// below it (a failure or a cap does). Between the rows is a channel no step
// stands in, and every edge that is not one straight line runs along a lane of
// it: so no edge ever crosses a step.

const MARGIN = 20;
const NODE_HEIGHT = 52;
const NODE_MIN = 132;
const END_WIDTH = 72;
export const PADDING = 14;
// The room for a character in the three texts of the drawing: a little over what
// Hanken Grotesk needs, so that words fit while another face stands in for it.
const TITLE_CHAR = 6.8;
const KIND_CHAR = 6.1;
const LABEL_CHAR = 5.9;
export const LINE = 13;
// Room for the words over a step ("passed over", "now").
const OVER = 18;
const GAP = 72;
const CHANNEL = 44;
// Between two lanes, and between the main row and the nearest one.
const LANE_SPACE = 15;
const LANE_START = 18;
const PORT = 20;
const TURN = 8;
const ARROW = 7;
const DIRECT_CHARS = 18;
const LANE_CHARS = 34;

/** The box of a straight piece of an edge. */
const boxOf = (a, b) => ({ low: Math.min(a.x, b.x), high: Math.max(a.x, b.x), top: Math.min(a.y, b.y), bottom: Math.max(a.y, b.y) });

/** The box of one line of an edge's words, `{ text, x, y, anchor }`, as `{ low, high, top, bottom }`. */
export function textBox({ text, x, y, anchor }) {
  const width = text.length * LABEL_CHAR;
  const low = anchor === "middle" ? x - width / 2 : anchor === "end" ? x - width : x;
  return { low, high: low + width, top: y - 10, bottom: y + 3 };
}

const NEAR = 3;
const meet = (a, b) => a.low < b.high + NEAR && a.high > b.low - NEAR && a.top < b.bottom + NEAR && a.bottom > b.top - NEAR;

const textWidth = (lines) => Math.max(0, ...lines.map((line) => line.text.length * LABEL_CHAR));

/** Words cut into lines of about `size` characters; each line keeps what it says of the text. */
function wrap(parts, size) {
  return parts.flatMap(({ text, ...kind }) => {
    const lines = [];
    for (const word of text.split(" ")) {
      const last = lines[lines.length - 1];
      if (last !== undefined && last.length + word.length + 1 <= size) lines[lines.length - 1] = `${last} ${word}`;
      else lines.push(word);
    }
    return lines.map((line) => ({ text: line, ...kind }));
  });
}

/** The row a task goes along: from the first step, each step's main edge, until one leads back or nowhere. */
function mainRow(nodes, edges) {
  const row = [];
  let at = nodes[0]?.id;
  while (at !== undefined && !row.includes(at)) {
    row.push(at);
    at = edges.find((edge) => edge.from === at && edge.main)?.to;
  }
  return row;
}

/** Each step's row (-1 above, 0, 1 below) and column. */
function places(nodes, edges) {
  const main = mainRow(nodes, edges);
  const place = new Map(main.map((id, column) => [id, { row: 0, column }]));
  const taken = new Set();
  let waiting = nodes.filter((node) => !place.has(node.id));
  while (waiting.length) {
    // A step reached from one that has a place goes first; one nothing reaches stands at the start.
    const next = waiting.find((node) => edges.some((edge) => edge.to === node.id && place.has(edge.from))) ?? waiting[0];
    const into = edges.filter((edge) => edge.to === next.id && place.has(edge.from));
    const row = into.some((edge) => edge.forward && place.get(edge.from).row <= 0) ? -1 : 1;
    const fromMain = into.map((edge) => place.get(edge.from)).filter((at) => at.row === 0).map((at) => at.column);
    const fromBeside = into.map((edge) => place.get(edge.from)).filter((at) => at.row === row).map((at) => at.column + 1);
    let column = Math.max(0, fromMain.length ? Math.min(...fromMain) + (row < 0 ? 1 : 0) : 0, ...fromBeside);
    while (taken.has(`${row}:${column}`)) column += 1;
    taken.add(`${row}:${column}`);
    place.set(next.id, { row, column });
    waiting = waiting.filter((node) => node !== next);
  }
  return place;
}

/**
 * Put items `{ low, high, lines, upright }` in lanes of a channel; their
 * offsets from the main row. The words of upright edges come nearest it, then
 * the short lanes, so that a long one never passes between a step and a short one.
 */
function assignLanes(items) {
  const lanes = [];
  for (const item of [...items].sort((a, b) => Boolean(b.upright) - Boolean(a.upright) || a.high - a.low - (b.high - b.low))) {
    let lane = lanes.findIndex((others) => others.every((other) => item.high <= other.low || item.low >= other.high));
    if (lane < 0) lane = lanes.push([]) - 1;
    lanes[lane].push(item);
    item.lane = lane;
  }
  let offset = 0;
  const offsets = lanes.map((others) => {
    const height = Math.max(1, ...others.map((item) => item.lines.length)) * LINE + LANE_SPACE;
    const middle = offset + LANE_START + height / 2;
    offset += height;
    return middle;
  });
  for (const item of items) item.offset = offsets[item.lane];
  return lanes.length ? offset + LANE_START : 0;
}

/** A line along the points, its corners rounded. */
function rounded(points) {
  const [first, ...rest] = points;
  const parts = [`M ${first.x} ${first.y}`];
  rest.forEach((point, index) => {
    const next = rest[index + 1];
    if (!next) {
      parts.push(`L ${point.x} ${point.y}`);
      return;
    }
    const before = index ? rest[index - 1] : first;
    const step = (to) => {
      const [dx, dy] = [to.x - point.x, to.y - point.y];
      const far = Math.hypot(dx, dy) || 1;
      const by = Math.min(TURN, far / 2);
      return `${point.x + (dx / far) * by} ${point.y + (dy / far) * by}`;
    };
    parts.push(`L ${step(before)}`, `Q ${point.x} ${point.y} ${step(next)}`);
  });
  return parts.join(" ");
}

const ARROWS = {
  right: ({ x, y }) => `M ${x} ${y} l ${-ARROW} -4 v 8 z`,
  up: ({ x, y }) => `M ${x} ${y} l -4 ${ARROW} h 8 z`,
  down: ({ x, y }) => `M ${x} ${y} l -4 ${-ARROW} h 8 z`,
};

/**
 * Lay out `nodes` (`{ id, title, kind, end?, visits?, over? }`, in the workflow's order; `over`: words stand over it) and
 * `edges` (`{ from, to, main, forward, label: [{ text, condition }] }`: `main`
 * is the way on when all goes well, `forward` a way on a condition chooses).
 * Returns `{ width, height, nodes, edges }`: each node with its box, each edge
 * with its `path`, its `arrow` and its label's lines, each `{ text, x, y, anchor }`.
 */
export function layoutWorkflow(nodes, edges) {
  const place = places(nodes, edges);
  const at = (id) => place.get(id);
  const boxes = new Map(
    nodes.map((node) => [
      node.id,
      {
        width: node.end
          ? END_WIDTH
          : Math.max(NODE_MIN, Math.ceil(Math.max((node.title.length + (node.visits ? 3 : 0)) * TITLE_CHAR, node.kind.length * KIND_CHAR)) + 2 * PADDING),
        height: NODE_HEIGHT,
      },
    ]),
  );
  // Room over the steps only where something is said there.
  const over = nodes.some((node) => node.over) ? OVER : 0;
  const occupied = new Set(nodes.map((node) => `${at(node.id).row}:${at(node.id).column}`));

  const routed = edges.map((edge) => {
    const [from, to] = [at(edge.from), at(edge.to)];
    const between = Array.from({ length: Math.max(0, to.column - from.column - 1) }, (_, index) => from.column + index + 1);
    let way = "lane";
    if (from.row === to.row && to.column > from.column && !between.some((column) => occupied.has(`${from.row}:${column}`))) way = "straight";
    else if (from.column === to.column && Math.abs(from.row - to.row) === 1) way = "upright";
    else if (from.row * to.row === -1) way = "around";
    // The channel it runs in: above the main row or below it. On the main row, a way ahead runs above and one back below.
    const channel = from.row || to.row || (to.column > from.column ? -1 : 1);
    const lines = wrap(edge.label, way === "straight" ? DIRECT_CHARS : LANE_CHARS);
    return { edge, from, to, way, channel, lines };
  });

  // Columns: as wide as their widest step, and apart by what the line between them says.
  const columns = Math.max(...[...place.values()].map((value) => value.column)) + 1;
  const widths = Array.from({ length: columns }, (_, column) =>
    Math.max(END_WIDTH, ...nodes.filter((node) => at(node.id).column === column).map((node) => boxes.get(node.id).width)),
  );
  const gaps = Array.from({ length: columns }, (_, column) =>
    Math.max(
      GAP,
      ...routed
        .filter((route) => route.way === "straight" && route.from.column === column && route.to.column === column + 1)
        .map((route) => textWidth(route.lines) + 16),
    ),
  );
  const lefts = widths.map((_, column) => MARGIN + widths.slice(0, column).reduce((sum, value, index) => sum + value + gaps[index], 0));
  // An upright edge's words stand beside it: room for them past the last column.
  const centre = (column) => lefts[column] + widths[column] / 2;
  for (const node of nodes) {
    const box = boxes.get(node.id);
    box.x = centre(at(node.id).column) - box.width / 2;
  }

  // The ports: where each edge touches a step's side. Edges to the left stand at the left; of those going one way,
  // the one with the nearest lane is outermost, so that two never cross beside the step.
  const lanesOf = { [-1]: [], 1: [] };
  const stubs = [];
  for (const route of routed) {
    if (route.way === "straight") continue;
    const ends = [
      { route, id: route.edge.from, end: "from", other: route.to },
      { route, id: route.edge.to, end: "to", other: route.from },
    ];
    stubs.push(...ends.map((stub) => ({ ...stub, side: at(stub.id).row === 0 ? (route.way === "around" ? 0 : route.channel) : -at(stub.id).row })));
    const [a, b] = [centre(route.from.column), centre(route.to.column)];
    if (route.way === "upright") {
      const width = textWidth(route.lines) + 12;
      const down = route.to.row > route.from.row;
      route.item = { low: down ? a : a - width, high: down ? a + width : a, lines: route.lines, route, upright: true };
      lanesOf[route.channel].push(route.item);
    } else if (route.way === "around") {
      const side = lefts[route.from.column] + widths[route.from.column] + gaps[route.from.column] / 2;
      route.gapX = side;
      route.first = { low: Math.min(a, side), high: Math.max(a, side), lines: [], route };
      route.item = { low: Math.min(b, side), high: Math.max(b, side), lines: route.lines, route };
      lanesOf[route.from.row].push(route.first);
      lanesOf[route.to.row].push(route.item);
    } else {
      route.item = { low: Math.min(a, b), high: Math.max(a, b), lines: route.lines, route };
      lanesOf[route.channel].push(route.item);
    }
  }
  const has = (row) => [...place.values()].some((value) => value.row === row);
  const channelHeight = (row) => {
    const height = assignLanes(lanesOf[row]);
    return has(row) ? Math.max(CHANNEL, height + over) : height;
  };
  const above = channelHeight(-1);
  const below = channelHeight(1);

  const rank = (stub) => {
    const { column, row } = at(stub.id);
    const away = stub.other.column - column;
    const lane = (stub.end === "from" ? (stub.route.first ?? stub.route.item) : stub.route.item).offset;
    // Near lanes are outermost seen from the main row, and innermost seen from a row beside it.
    const near = row === 0 ? lane : -lane;
    // Of two upright edges the one going down stands at the right, where its words are.
    if (away === 0) return stub.route.to.row > stub.route.from.row ? 0.1 : -0.1;
    return away < 0 ? -10000 + near : 10000 - near;
  };
  // The main row first: an upright edge stands where the main row's end of it does.
  for (const node of [...nodes].sort((a, b) => Math.abs(at(a.id).row) - Math.abs(at(b.id).row))) {
    const box = boxes.get(node.id);
    for (const side of [-1, 1]) {
      const mine = stubs.filter((stub) => stub.id === node.id && stub.side === side).sort((a, b) => rank(a) - rank(b));
      const spread = Math.min(PORT, (box.width - 24) / Math.max(1, mine.length - 1));
      const upright = mine.findIndex((stub) => stub.route.way === "upright");
      const lastUpright = mine.findLastIndex((stub) => stub.route.way === "upright");
      const beside = at(node.id).row !== 0;
      const start =
        beside && upright >= 0 ? mine[upright].route.uprightX - upright * spread : box.x + box.width / 2 - ((mine.length - 1) / 2) * spread;
      mine.forEach((stub, index) => {
        // A row beside the main one stands half a step aside, so that no line reads as going on from one over it.
        const aside = !beside ? 0 : upright < 0 || index > lastUpright ? spread / 2 : index < upright ? -spread / 2 : 0;
        const x = start + index * spread + aside;
        stub.route[`${stub.end}X`] = x;
        if (stub.route.way === "upright" && at(node.id).row === 0) stub.route.uprightX = x;
      });
    }
  }
  for (const route of routed) {
    if (route.way === "upright") {
      route.fromX = route.uprightX;
      route.toX = route.uprightX;
    }
  }

  const top = MARGIN + over + (has(-1) ? NODE_HEIGHT : 0) + above;
  const rowTop = { [-1]: MARGIN + over, 0: top, 1: top + NODE_HEIGHT + below };
  for (const node of nodes) {
    const box = boxes.get(node.id);
    box.y = rowTop[at(node.id).row] + (NODE_HEIGHT - box.height) / 2;
  }
  // The channel's lanes, measured from the main row's edge.
  const laneY = (channel, offset) => (channel < 0 ? top - offset : top + NODE_HEIGHT + offset);
  // Where a step's side is, seen from a channel.
  const sideY = (id, channel) => {
    const box = boxes.get(id);
    const under = at(id).row === 0 ? channel > 0 : at(id).row < 0;
    return under ? box.y + box.height : box.y;
  };

  for (const route of routed) {
    const { edge } = route;
    if (route.way === "straight") {
      const [a, b] = [boxes.get(edge.from), boxes.get(edge.to)];
      const y = a.y + a.height / 2;
      route.points = [{ x: a.x + a.width, y }, { x: b.x, y }];
      route.pointing = "right";
    } else {
      const last = route.way === "around" ? route.to.row : route.channel;
      const first = route.way === "around" ? route.from.row : route.channel;
      const start = { x: route.fromX, y: sideY(edge.from, first) };
      const end = { x: route.toX, y: sideY(edge.to, last) };
      const y = laneY(last, route.item.offset);
      route.y = y;
      if (route.way === "upright") route.points = [start, end];
      else if (route.way === "around") {
        const from = laneY(first, route.first.offset);
        route.points = [start, { x: start.x, y: from }, { x: route.gapX, y: from }, { x: route.gapX, y }, { x: end.x, y }, end];
      } else route.points = [start, { x: start.x, y }, { x: end.x, y }, end];
      route.pointing = end.y < route.points[route.points.length - 2].y ? "up" : "down";
    }
  }

  // The words of an edge stand where no step, no other edge and no other words are.
  const segments = routed.flatMap((route) =>
    route.points.slice(1).map((point, index) => ({ route, ...boxOf(route.points[index], point) })),
  );
  const steps = [...boxes.values()].map((box) => ({ low: box.x, high: box.x + box.width, top: box.y, bottom: box.y + box.height }));
  const placed = [];
  const isFree = (route, label) =>
    label.every((line) => {
      const room = textBox(line);
      return (
        !segments.some((segment) => (segment.route !== route || line.anchor !== "middle") && meet(room, segment)) &&
        !steps.some((step) => meet(room, step)) &&
        !placed.some((other) => meet(room, other))
      );
    });
  const linesAt = (route, x, y, anchor) => {
    const first = y - ((route.lines.length - 1) * LINE) / 2 + 4;
    return route.lines.map((line, index) => ({ ...line, x, y: first + index * LINE, anchor }));
  };

  /** Over a straight edge its outcome; a condition, or what a person did, under it. */
  function straightLabel({ points, lines }) {
    const end = points[points.length - 1];
    const x = (points[0].x + end.x - ARROW) / 2;
    const upper = lines.filter((line) => !line.condition);
    const under = lines.filter((line) => line.condition);
    return [
      ...upper.map((line, index) => ({ ...line, x, y: end.y - 8 - (upper.length - 1 - index) * LINE, anchor: "middle" })),
      ...under.map((line, index) => ({ ...line, x, y: end.y + 17 + index * LINE, anchor: "middle" })),
    ];
  }

  /** On a lane: as near its middle as there is room. */
  function laneLabel(route) {
    const [start, end] = [route.way === "around" ? route.gapX : route.points[0].x, route.points[route.points.length - 1].x];
    const [low, high] = [Math.min(start, end), Math.max(start, end)];
    const half = textWidth(route.lines) / 2 + 5;
    const middle = (low + high) / 2;
    for (let away = 0; middle - away - half >= low + TURN; away += 6) {
      for (const x of [middle - away, middle + away]) {
        const label = linesAt(route, x, route.y, "middle");
        if (isFree(route, label)) return label;
      }
    }
    return linesAt(route, middle, route.y, "middle");
  }

  /** Beside an upright edge, at its lane first, then further along it, on the side it is read from or on the other. */
  function uprightLabel(route) {
    const [start, end] = route.points;
    const side = end.y > start.y ? 1 : -1;
    const beside = (y, to) => linesAt(route, end.x + to * 7, y, to > 0 ? "start" : "end");
    const [low, high] = [Math.min(start.y, end.y), Math.max(start.y, end.y)];
    for (let away = 0; away <= high - low; away += 2) {
      for (const y of [route.y + away, route.y - away]) {
        if (y < low || y > high) continue;
        for (const to of [side, -side]) if (isFree(route, beside(y, to))) return beside(y, to);
      }
    }
    return beside(route.y, side);
  }

  // Those with the least choice of place first.
  const LABELS = { straight: straightLabel, upright: uprightLabel, lane: laneLabel, around: laneLabel };
  const labels = new Map();
  for (const way of Object.keys(LABELS)) {
    for (const route of routed.filter((each) => each.way === way)) {
      const label = LABELS[way](route);
      labels.set(route, label);
      placed.push(...label.map(textBox));
    }
  }

  const drawn = routed.map((route) => {
    const { edge, points } = route;
    const end = points[points.length - 1];
    // The line ends where its arrowhead starts.
    const before = points[points.length - 2];
    const cut = { x: end.x - Math.sign(end.x - before.x) * (ARROW - 1), y: end.y - Math.sign(end.y - before.y) * (ARROW - 1) };
    return { ...edge, path: rounded([...points.slice(0, -1), cut]), arrow: ARROWS[route.pointing](end), label: labels.get(route) };
  });

  const texts = drawn.flatMap((edge) => edge.label.map(textBox));
  const right = Math.max(...[...boxes.values()].map((box) => box.x + box.width), ...texts.map((text) => text.high)) + MARGIN;
  // The first step stands on the page's left edge (docs/design/look/13-workflow.html), its line whole.
  const left = Math.min(MARGIN - 1, ...texts.map((text) => text.low - MARGIN));
  const bottom = has(1) ? rowTop[1] + NODE_HEIGHT : top + NODE_HEIGHT + below;
  return {
    left: Math.floor(left),
    width: Math.ceil(right - left),
    height: Math.ceil(bottom + MARGIN),
    nodes: nodes.map((node) => ({ ...node, ...boxes.get(node.id), row: at(node.id).row, column: at(node.id).column })),
    edges: drawn,
  };
}
