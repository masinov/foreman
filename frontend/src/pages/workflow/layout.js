// Where each step and each edge of a workflow's drawing goes
// (docs/design/navigation-draft/10 and 11). Pure: it knows nothing of what a
// step does, only which one a task mostly goes to next.
//
// The steps a task goes through when all goes well stand in one row, from left
// to right. A step beside that row stands above it (a condition leads there) or
// below it (a failure or a cap does). Between the rows is a channel no step
// stands in, and every edge that is not one straight line runs along a lane of
// it: so no edge ever crosses a step.

const MARGIN = 20;
const NODE_HEIGHT = 52;
const END_HEIGHT = 32;
const NODE_MIN = 150;
const END_WIDTH = 76;
const PADDING = 10;
// The room for a character in the three texts of the drawing: a little over what
// Hanken Grotesk needs, so that words fit while another face stands in for it.
const TITLE_CHAR = 6.8;
const KIND_CHAR = 6.1;
const LABEL_CHAR = 5.9;
export const LINE = 13;
// Room for the words over a step ("passed over", "now").
const OVER = 18;
const GAP = 56;
const CHANNEL = 44;
const PORT = 16;
const TURN = 8;
const ARROW = 7;
const DIRECT_CHARS = 18;
const LANE_CHARS = 34;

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
    const height = Math.max(1, ...others.map((item) => item.lines.length)) * LINE + 8;
    const middle = offset + 10 + height / 2;
    offset += height;
    return middle;
  });
  for (const item of items) item.offset = offsets[item.lane];
  return lanes.length ? offset + 14 : 0;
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
 * Lay out `nodes` (`{ id, title, kind, end? }`, in the workflow's order) and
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
          : Math.max(NODE_MIN, Math.ceil(Math.max((node.title.length + 3) * TITLE_CHAR, node.kind.length * KIND_CHAR)) + 2 * PADDING),
        height: node.end ? END_HEIGHT : NODE_HEIGHT,
      },
    ]),
  );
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
    return has(row) ? Math.max(CHANNEL, height + OVER) : height;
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

  const top = MARGIN + (has(-1) ? OVER + NODE_HEIGHT : 0) + above + (has(-1) ? 0 : OVER);
  const rowTop = { [-1]: MARGIN + OVER, 0: top, 1: top + NODE_HEIGHT + below };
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

  // The words of a lane stand on it, where no other edge goes through them.
  const uprights = routed.flatMap((route) =>
    route.points.slice(1).flatMap((point, index) => {
      const before = route.points[index];
      return before.x === point.x ? [{ route, x: point.x, low: Math.min(before.y, point.y), high: Math.max(before.y, point.y) }] : [];
    }),
  );
  function labelX(route, low, high) {
    const half = textWidth(route.lines) / 2 + 5;
    const tall = (route.lines.length * LINE) / 2;
    const middle = (low + high) / 2;
    const free = (x) =>
      uprights.every((line) => Math.abs(line.x - x) > half || line.high < route.y - tall || line.low > route.y + tall);
    for (let away = 0; middle - away - half >= low + TURN; away += 6) {
      if (free(middle - away)) return middle - away;
      if (free(middle + away)) return middle + away;
    }
    return middle;
  }

  const drawn = routed.map((route) => {
    const { edge, points, lines } = route;
    const end = points[points.length - 1];
    // The line ends where its arrowhead starts.
    const before = points[points.length - 2];
    const cut = { x: end.x - Math.sign(end.x - before.x) * (ARROW - 1), y: end.y - Math.sign(end.y - before.y) * (ARROW - 1) };
    let label;
    if (route.way === "straight") {
      const x = (points[0].x + end.x - ARROW) / 2;
      // The outcome over the line; a condition, or what a person did, under it.
      const over = lines.filter((line) => !line.condition);
      const under = lines.filter((line) => line.condition);
      label = [
        ...over.map((line, index) => ({ ...line, x, y: end.y - 8 - (over.length - 1 - index) * LINE, anchor: "middle" })),
        ...under.map((line, index) => ({ ...line, x, y: end.y + 17 + index * LINE, anchor: "middle" })),
      ];
    } else {
      const first = route.y - ((lines.length - 1) * LINE) / 2 + 4;
      const down = end.y > points[0].y;
      const [x, anchor] =
        route.way === "upright"
          ? [end.x + (down ? 7 : -7), down ? "start" : "end"]
          : [
              route.way === "around"
                ? labelX(route, Math.min(route.gapX, end.x), Math.max(route.gapX, end.x))
                : labelX(route, Math.min(points[0].x, end.x), Math.max(points[0].x, end.x)),
              "middle",
            ];
      label = lines.map((line, index) => ({ ...line, x, y: first + index * LINE, anchor }));
    }
    return { ...edge, path: rounded([...points.slice(0, -1), cut]), arrow: ARROWS[route.pointing](end), label };
  });

  const texts = drawn.flatMap((edge) =>
    edge.label.map((line) => {
      const width = line.text.length * LABEL_CHAR;
      return line.anchor === "middle" ? [line.x - width / 2, line.x + width / 2] : line.anchor === "end" ? [line.x - width, line.x] : [line.x, line.x + width];
    }),
  );
  const right = Math.max(...[...boxes.values()].map((box) => box.x + box.width), ...texts.map(([, high]) => high)) + MARGIN;
  // The first step stands on the page's left edge (docs/design/look/13-workflow.html), its line whole.
  const left = Math.min(MARGIN - 1, ...texts.map(([low]) => low - MARGIN));
  const bottom = has(1) ? rowTop[1] + NODE_HEIGHT : top + NODE_HEIGHT + below;
  return {
    left: Math.floor(left),
    width: Math.ceil(right - left),
    height: Math.ceil(bottom + MARGIN),
    nodes: nodes.map((node) => ({ ...node, ...boxes.get(node.id), row: at(node.id).row, column: at(node.id).column })),
    edges: drawn,
  };
}
