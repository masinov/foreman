import React from "react";

// Geometry of the drawing, in SVG units. The rail of steps runs down the
// middle; lines that leave it for another step run in lanes to its left, the
// way a branch is drawn beside the trunk.
const ROW = 46;
const TOP = 20;
const LANE = 18;
const RADIUS = 5;
const ARROW_LEN = 5.5;
const ARROW_HALF = 2;
// The text beside the rail is given the room its longest line needs, between
// these bounds; a character is about this wide in each of the two sizes.
const TEXT_MIN = 160;
const TEXT_MAX = 420;
const TITLE_CHAR = 7.4;
const SMALL_CHAR = 6;
const TURN = 4;

const y = (row) => TOP + row * ROW;

/**
 * Put each line in a lane. A line is every route into one step from one side
 * (from below it, or from above it): `{ target, back, sources }`. Two lines
 * share a lane when the rows they cover do not overlap.
 */
function lanes(lines) {
  const taken = [];
  const sorted = [...lines].sort((a, b) => a.top - b.top || a.bottom - b.bottom);
  for (const line of sorted) {
    let lane = 0;
    while (taken[lane]?.some((other) => !(line.bottom < other.top || line.top > other.bottom))) lane += 1;
    (taken[lane] ??= []).push(line);
    line.lane = lane;
  }
  return taken.length;
}

/**
 * Spread multiple connectors touching the same node vertically so incoming
 * arrowheads and outgoing stubs never stack on top of one another.
 *
 * Ordering at each row avoids line crossings:
 *  - stubs whose vertical wire goes UP (row === line.bottom): inner lane first (topmost)
 *  - stubs passing into the middle of a multi-source line: center
 *  - stubs whose vertical wire goes DOWN (row === line.top): outer lane first, inner lane last (bottommost)
 */
function rowPortOffsets(lines) {
  const perRow = new Map();
  lines.forEach((line, lineIdx) => {
    for (const row of [line.target, ...line.sources]) {
      const side = row === line.bottom ? 0 : row === line.top ? 2 : 1;
      (perRow.get(row) ?? perRow.set(row, []).get(row)).push({ lineIdx, lane: line.lane, side });
    }
  });
  const offsets = new Map();
  for (const [row, stubs] of perRow.entries()) {
    if (stubs.length === 1) {
      offsets.set(`${stubs[0].lineIdx}:${row}`, 0);
      continue;
    }
    stubs.sort((a, b) => {
      if (a.side !== b.side) return a.side - b.side;
      // Upward stubs: inner lane (smaller) on top; downward stubs: inner lane on bottom.
      return a.side === 0 ? a.lane - b.lane : b.lane - a.lane;
    });
    const gap = stubs.length === 2 ? 5.5 : 4.5;
    const start = -((stubs.length - 1) * gap) / 2;
    stubs.forEach((stub, idx) => {
      offsets.set(`${stub.lineIdx}:${row}`, start + idx * gap);
    });
  }
  return offsets;
}

/**
 * A workflow drawn as a graph: the steps in order on a rail, a task going
 * down it, and a line beside the rail wherever a task leaves the order, back
 * to an earlier step or ahead to a later one. Under each step, the same in
 * words. `rows` are `{ key, title, who, on, routes: [{ to, words }], stops: [words], nexts: [words] }`
 * (`on`: some ending leads to the row below)
 * with `to` a row index; `end` adds the closing row a task finishes at.
 */
export function WorkflowGraph({ rows, end, selected, onSelect, label }) {
  const count = rows.length + (end ? 1 : 0);
  const byTarget = new Map();
  rows.forEach((row, index) => {
    for (const route of row.routes) {
      const back = route.to < index;
      const id = `${back ? "b" : "a"}${route.to}`;
      const line = byTarget.get(id) ?? { target: route.to, back, sources: [] };
      if (!line.sources.includes(index)) line.sources.push(index);
      byTarget.set(id, line);
    }
  });
  const lines = [...byTarget.values()].map((line) => ({
    ...line,
    top: Math.min(line.target, ...line.sources),
    bottom: Math.max(line.target, ...line.sources),
  }));
  const targetLabel = (idx) => (idx >= rows.length ? "Done" : String(idx + 1));
  const sentence = (row, at) =>
    [
      ...(row.nexts?.length ? [`${row.nexts.join(", ")} ↓ ${targetLabel(at + 1)}`] : []),
      ...Object.entries(
        row.routes.reduce((groups, route) => {
          (groups[route.to] ??= []).push(route.words);
          return groups;
        }, {}),
      ).map(([to, words]) => `${words.join(", ")} ${Number(to) < at ? "↩" : "↪"} ${targetLabel(Number(to))}`),
      ...(row.stops.length ? [`${row.stops.join(", ")}: waits for a user`] : []),
    ].join("  ·  ");

  const laneCount = lanes(lines);
  const portOffsets = rowPortOffsets(lines);
  const rail = laneCount * LANE + LANE;
  const textX = rail + RADIUS + 10;
  const longest = Math.max(
    ...rows.map((row, index) =>
      Math.max(
        (String(index + 1).length + row.title.length) * TITLE_CHAR + row.who.length * SMALL_CHAR + 28,
        sentence(row, index).length * SMALL_CHAR,
      ),
    ),
    0,
  );
  const textWidth = Math.min(TEXT_MAX, Math.max(TEXT_MIN, Math.ceil(longest) + 14));
  const width = textX + textWidth;
  const height = TOP + (count - 1) * ROW + 30;
  const lineX = (line) => rail - LANE - line.lane * LANE;

  const hasAhead = lines.some((line) => !line.back);
  const hasBack = lines.some((line) => line.back);

  return (
    <div className="wf-graph__wrap" role="group" aria-label={label}>
      <svg className="wf-graph" width={width} height={height} viewBox={`0 0 ${width} ${height}`}>
        {rows.map((row, index) =>
          // The way down from a step is drawn only where a task can take it.
          row.on && index + 1 < count ? (
            <g key={row.key} className="wf-graph__rail">
              <line x1={rail} y1={y(index) + RADIUS} x2={rail} y2={y(index + 1) - RADIUS - 6} />
              <path className="wf-graph__arrow" d={`M ${rail} ${y(index + 1) - RADIUS - 1} l -3.5 -6 h 7 z`} />
            </g>
          ) : null,
        )}
        {lines.map((line, lineIdx) => {
          const x = lineX(line);
          const stubY = (row) => y(row) + (portOffsets.get(`${lineIdx}:${row}`) ?? 0);
          const topY = stubY(line.top);
          const bottomY = stubY(line.bottom);
          const targetY = stubY(line.target);
          return (
            <g
              key={`${line.back}-${line.target}`}
              className={line.back ? "wf-graph__line wf-graph__line--back" : "wf-graph__line wf-graph__line--ahead"}
            >
              <line x1={x} y1={topY + TURN} x2={x} y2={bottomY - TURN} />
              {[line.target, ...line.sources].map((row) => {
                const rowY = stubY(row);
                const isTarget = row === line.target;
                // Stop incoming lines at the arrowhead base so strokes never cut across the triangle.
                const startX = isTarget ? rail - RADIUS - ARROW_LEN - 1 : rail - RADIUS;
                const bend = row === line.top ? TURN : row === line.bottom ? -TURN : 0;
                return (
                  <path
                    key={row}
                    d={
                      bend
                        ? `M ${startX} ${rowY} H ${x + TURN} Q ${x} ${rowY} ${x} ${rowY + bend}`
                        : `M ${startX} ${rowY} H ${x}`
                    }
                  />
                );
              })}
              <path
                className="wf-graph__arrow"
                d={`M ${rail - RADIUS - 1} ${targetY} l ${-ARROW_LEN} ${-ARROW_HALF} v ${ARROW_HALF * 2} z`}
              />
            </g>
          );
        })}
        {rows.map((row, index) => {
          const words = sentence(row, index);
          return (
            <g
              key={row.key}
              className={row.key === selected ? "wf-graph__step wf-graph__step--selected" : "wf-graph__step"}
              role="button"
              tabIndex={0}
              aria-pressed={row.key === selected}
              aria-label={`Step ${index + 1}: ${row.title}`}
              onClick={() => onSelect(row.key)}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  onSelect(row.key);
                }
              }}
            >
              <rect className="wf-graph__hit" x={textX - 6} y={y(index) - 15} width={textWidth} height={ROW - 6} rx="3" />
              <circle className="wf-graph__node" cx={rail} cy={y(index)} r={RADIUS} />
              <text className="wf-graph__title" x={textX} y={y(index) + 4}>
                <tspan className="wf-graph__number">{index + 1}</tspan>
                <tspan dx="8">{row.title}</tspan>
                <tspan className="wf-graph__who" dx="8">
                  {row.who}
                </tspan>
              </text>
              <text className="wf-graph__words" x={textX} y={y(index) + 20}>
                {words ? <title>{words}</title> : null}
                {words}
              </text>
            </g>
          );
        })}
        {end ? (
          <g className="wf-graph__end">
            <circle className="wf-graph__node" cx={rail} cy={y(rows.length)} r={RADIUS} />
            <text className="wf-graph__title" x={textX} y={y(rows.length) + 4}>
              Done
            </text>
          </g>
        ) : null}
      </svg>
      <div className="wf-graph__legend" aria-label="Graph legend">
        <span className="wf-graph__legend-item">
          <svg className="wf-graph__swatch wf-graph__swatch--rail" viewBox="0 0 18 10" aria-hidden="true">
            <line x1="1" y1="5" x2="12" y2="5" />
            <path d="M 17 5 l -5 -3 v 6 z" />
          </svg>
          Next step
        </span>
        {hasAhead ? (
          <span className="wf-graph__legend-item">
            <svg className="wf-graph__swatch wf-graph__swatch--ahead" viewBox="0 0 18 10" aria-hidden="true">
              <line x1="1" y1="5" x2="12" y2="5" />
              <path d="M 17 5 l -5 -3 v 6 z" />
            </svg>
            Skip ahead
          </span>
        ) : null}
        {hasBack ? (
          <span className="wf-graph__legend-item">
            <svg className="wf-graph__swatch wf-graph__swatch--back" viewBox="0 0 18 10" aria-hidden="true">
              <line x1="1" y1="5" x2="12" y2="5" />
              <path d="M 17 5 l -5 -3 v 6 z" />
            </svg>
            Send back
          </span>
        ) : null}
      </div>
    </div>
  );
}
