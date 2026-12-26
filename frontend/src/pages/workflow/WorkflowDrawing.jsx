import React, { useMemo } from "react";

import { humanize, plural } from "../../ui/format";
import { drawingOf, overWords } from "./drawingWords";
import { layoutWorkflow, LINE, PADDING } from "./layout";

import "../../styles/workflow.css";

const names = (base, flags) => [base, ...Object.entries(flags).filter(([, on]) => on).map(([name]) => `${base}--${name}`)].join(" ");

function Edge({ edge }) {
  return (
    <g className={names("wf-edge", { taken: edge.taken, override: edge.override })} data-edge={`${edge.from}>${edge.to}`}>
      <path className="wf-edge__line" d={edge.path} />
      <path className="wf-edge__arrow" d={edge.arrow} />
    </g>
  );
}

function EdgeWords({ edge }) {
  return edge.label.map((line, index) => (
    <text key={index} className={names("wf-edge__label", { condition: line.condition })} x={line.x} y={line.y} textAnchor={line.anchor}>
      {line.text}
    </text>
  ));
}

/** The words over a step: where it is now at the left, what a condition or a person did at the right. */
function Over({ node, nowWords }) {
  const said = overWords(node);
  return (
    <>
      {node.now ? (
        <text className="wf-node__now" x={node.x} y={node.y - 7}>
          {nowWords || `now, visit ${node.now}`}
        </text>
      ) : null}
      {said ? (
        <text className="wf-node__over" x={node.x + node.width} y={node.y - 7 - (node.now ? LINE : 0)} textAnchor="end">
          {said}
        </text>
      ) : null}
    </>
  );
}

function Step({ node, nowWords }) {
  const flags = { taken: node.visits > 0, now: Boolean(node.now), over: node.passedOver > 0 && !node.visits };
  return (
    <g className={names("wf-node", flags)} data-step={node.id}>
      <rect className="wf-node__box" x={node.x} y={node.y} width={node.width} height={node.height} rx="8" />
      <text className={node.end ? "wf-node__title wf-node__title--end" : "wf-node__title"} x={node.x + PADDING} y={node.y + (node.end ? 31 : 22)}>
        {node.title}
      </text>
      {node.end ? null : (
        <text className="wf-node__kind" x={node.x + PADDING} y={node.y + 39}>
          {node.kind}
        </text>
      )}
      {node.visits && !node.end ? (
        <text className="wf-node__count" x={node.x + node.width - PADDING + 2} y={node.y + 22} textAnchor="end">
          {node.visits}
        </text>
      ) : null}
      <Over node={node} nowWords={nowWords} />
    </g>
  );
}

/** A key's own small drawing: the words beside it say what it is. */
function Swatch({ children }) {
  return (
    <svg className="wf-legend__swatch" viewBox="0 0 24 10" aria-hidden="true">
      {children}
    </svg>
  );
}

const line = <path className="wf-edge__line" d="M 0 5 H 24" />;

/**
 * A workflow drawn as a graph (docs/design/look/13-workflow.html;
 * docs/design/navigation-draft/10 and 11): its steps with who does each, its edges with their outcome, a condition in italics.
 * With `path` (`pathOf`), where one task or sprint went is laid over it: the
 * way bright and heavier with its visits counted, a person's override dashed and named, a
 * step passed over dashed and named, where it is now named over its step.
 * `pathWords` is what the key calls the way ("the path FOR-1 took").
 *
 * It is one picture, `label`led; the table beside it says the same in words.
 * It scrolls inside its own frame, which the keyboard reaches.
 */
export function WorkflowDrawing({ workflow, path = null, details = {}, decidedBy = undefined, label, pathWords = "", nowWords = "", notes = "" }) {
  const drawing = useMemo(() => {
    const { nodes, edges } = drawingOf(workflow, { path, details, decidedBy });
    return nodes.length ? layoutWorkflow(nodes, edges) : null;
  }, [workflow, path, details, decidedBy]);
  if (!drawing) return <p className="empty">This workflow has no steps.</p>;
  const { left, width, height, nodes, edges } = drawing;
  const has = (list, name) => list.some((item) => item[name]);
  const conditional = workflow.transitions.some((route) => route.when?.length);
  const marked = path || conditional || notes;
  return (
    <div className="wf-drawing">
      <div className="wf-drawing__frame" role="region" aria-label={`${label}, which scrolls sideways`} tabIndex={0}>
        <svg
          className="wf-drawing__svg"
          width={width}
          height={height}
          viewBox={`${left} 0 ${width} ${height}`}
          role="img"
          aria-label={label}
        >
          {/* The way taken is drawn last, over the edges it crosses. */}
          {[...edges].sort((a, b) => a.taken - b.taken).map((edge) => (
            <Edge key={`${edge.from}>${edge.to}`} edge={edge} />
          ))}
          {edges.map((edge) => (
            <EdgeWords key={`${edge.from}>${edge.to}`} edge={edge} />
          ))}
          {nodes.map((node) => (
            <Step key={node.id} node={node} nowWords={nowWords} />
          ))}
        </svg>
      </div>
      {marked ? (
        <ul className="wf-legend" aria-label="What the drawing's marks mean">
          {path ? (
            <li>
              <Swatch>
                <g className="wf-edge wf-edge--taken">{line}</g>
              </Swatch>
              {pathWords}; the number on a step: its visits
            </li>
          ) : null}
          {has(edges, "override") ? (
            <li>
              <Swatch>
                <g className="wf-edge wf-edge--taken wf-edge--override">{line}</g>
              </Swatch>
              a move made by an override
            </li>
          ) : null}
          {nodes.some((node) => node.putHere || node.takenOff || node.overrides) ? (
            <li>an override named over a step: a person put it there, took it off, or passed over a check there</li>
          ) : null}
          {path?.apart.length ? (
            <li>
              {plural(path.apart.length, "override")} by a person while it was at no step, so not drawn:{" "}
              {path.apart.map((outcome) => humanize(outcome).toLowerCase()).join(", ")}
            </li>
          ) : null}
          {nodes.some((node) => node.now) ? (
            <li>
              <Swatch>
                <g className="wf-node wf-node--now">
                  <rect className="wf-node__box" x="1" y="1" width="22" height="8" rx="2" />
                </g>
              </Swatch>
              where it is now
            </li>
          ) : null}
          {nodes.some((node) => node.passedOver && !node.visits) ? (
            <li>
              <Swatch>
                <g className="wf-node wf-node--over">
                  <rect className="wf-node__box" x="1" y="1" width="22" height="8" rx="2" />
                </g>
              </Swatch>
              a step passed over on a condition
            </li>
          ) : null}
          {conditional ? (
            <li>
              <em>an italic label</em>: a condition, read from recorded facts
            </li>
          ) : null}
          {notes ? <li>{notes}</li> : null}
        </ul>
      ) : null}
    </div>
  );
}
