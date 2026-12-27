import React, { useLayoutEffect, useRef } from "react";

import { Icon } from "../ui/Icon";
import { Link } from "./router";
import { isOpen } from "./tree";

function Count({ node }) {
  if (node.count === undefined || node.count === null) return null;
  return (
    <span className={node.attention ? "node__count node__count--attention" : "node__count"}>
      <span className="visually-hidden">, </span>
      {node.count}
      {node.attention ? <span className="visually-hidden"> need you</span> : null}
    </span>
  );
}

function Node({ node, depth, opened, onToggle, selected }) {
  const open = isOpen(node, opened);
  const current = selected.id === node.id;
  const classes = [
    "node",
    `node--depth-${depth}`,
    current ? "node--current" : "",
    node.dot ? "node--dotted" : "",
    node.more ? "node--more" : "",
  ];
  return (
    <li>
      <div className={classes.filter(Boolean).join(" ")}>
        <Link
          className="node__link"
          href={node.href}
          data-node={node.id}
          title={[[node.key, node.label].filter(Boolean).join(" "), node.status].filter(Boolean).join(", ")}
          // The page itself, or the nearest place in the bar to a page that is not in it.
          aria-current={current ? (selected.exact ? "page" : "true") : undefined}
        >
          {node.icon ? <Icon name={node.icon} /> : null}
          {node.dot ? (
            <span className={`status status--${node.tone}`}>
              <span className="status__dot" aria-hidden="true" />
            </span>
          ) : null}
          {node.key ? <span className="node__key">{node.key} </span> : null}
          <span className="node__label">{node.label}</span>
          {node.status ? <span className="visually-hidden">, {node.status}</span> : null}
          <Count node={node} />
        </Link>
        {node.children?.length ? (
          <button
            type="button"
            className="node__toggle"
            aria-expanded={open}
            aria-label={`What is in ${node.label}`}
            data-toggles={node.id}
            onClick={() => onToggle(node.id, !open)}
          >
            <Icon name={open ? "chevron-down" : "chevron-right"} />
          </button>
        ) : null}
      </div>
      {open ? (
        <ul className="tree__list">
          {node.children.map((child) => (
            <Node key={child.id} node={child} depth={depth + 1} opened={opened} onToggle={onToggle} selected={selected} />
          ))}
        </ul>
      ) : null}
    </li>
  );
}

function parentOf(nodes, id, parent = null) {
  for (const node of nodes) {
    if (node.id === id) return parent;
    const found = parentOf(node.children ?? [], id, node.id);
    if (found) return found;
  }
  return null;
}

/**
 * One group of the bar as nested lists of links. Every node is a link to its
 * page; what folds a node is a button of its own at the end of the row.
 *
 * The tree changes under the person as work moves. A node that held the focus
 * and is gone (its task finished) gives it to the node it was under, so a
 * person on the keyboard is not sent back to the top of the page.
 */
export function Tree({ label, labelledBy, nodes, opened, onToggle, selected }) {
  const root = useRef(null);
  const shown = useRef(nodes);
  // Read while rendering on purpose: once React has removed the node, the
  // document no longer says which one had the focus.
  const held = root.current?.contains(document.activeElement)
    ? (document.activeElement.dataset.node ?? document.activeElement.dataset.toggles ?? null)
    : null;

  useLayoutEffect(() => {
    const before = shown.current;
    shown.current = nodes;
    if (!held || (document.activeElement && document.activeElement !== document.body)) return;
    const links = [...(root.current?.querySelectorAll("[data-node]") ?? [])];
    for (let id = held; id; id = parentOf(before, id)) {
      const link = links.find((entry) => entry.dataset.node === id);
      if (link) {
        link.focus();
        return;
      }
    }
    links[0]?.focus();
  });

  return (
    <ul className="tree__list" ref={root} aria-label={label} aria-labelledby={labelledBy}>
      {nodes.map((node) => (
        <Node key={node.id} node={node} depth={0} opened={opened} onToggle={onToggle} selected={selected} />
      ))}
    </ul>
  );
}
