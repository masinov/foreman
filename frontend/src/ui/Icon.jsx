import React from "react";

// One set, drawn on a 16px grid with one stroke of 1.5px, in the colour of the
// words beside it (docs/design/look/). An icon never carries meaning alone: it
// sits beside a word, or its control has an accessible name. A status never
// has one.
const PATHS = {
  activity: "M1.5 8H4l2-5 3.5 10 2-5h3",
  branch: "M4 5.5a1.75 1.75 0 1 0 0-3.5 1.75 1.75 0 0 0 0 3.5zM4 5.5v8M12 8.5a1.75 1.75 0 1 0 0-3.5 1.75 1.75 0 0 0 0 3.5zM12 8.5c0 2.2-1.8 3-8 3",
  check: "m4.2 8.3 2.6 2.5 5-5.6",
  "chevron-down": "m5 6.5 3 3 3-3",
  "chevron-left": "m9.5 5-3 3 3 3",
  "chevron-right": "m6.5 5 3 3-3 3",
  "chevron-up": "m5 9.5 3-3 3 3",
  clock: "M8 14A6 6 0 1 0 8 2a6 6 0 0 0 0 12zM8 5v3l2 1.5",
  close: "M4.5 4.5l7 7M11.5 4.5l-7 7",
  down: "M8 3.5v9M4.25 8.75 8 12.5l3.75-3.75",
  edit: "M10.5 3 13 5.5 5.5 13H3v-2.5z",
  folder: "M2 4.5a1 1 0 0 1 1-1h3l1.5 1.7H13a1 1 0 0 1 1 1V12a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1z",
  inbox: "M2 9.5 4 3.5h8l2 6V13H2zM2 9.5h3.5l1 1.5h3l1-1.5H14",
  link: "M6.5 9.5l3-3M7 4.5 8.5 3a3 3 0 0 1 4.5 4.5L11.5 9M9 11.5 7.5 13A3 3 0 0 1 3 8.5L4.5 7",
  machines: "M2.5 3h11v4h-11zM2.5 9h11v4h-11zM5 5h.01M5 11h.01",
  menu: "M2.5 4.5h11M2.5 8h11M2.5 11.5h11",
  more: "M3.5 8h.01M8 8h.01M12.5 8h.01",
  panel: "M2 3h12v10H2zM10 3v10",
  "panel-left": "M2 3h12v10H2zM6 3v10",
  pause: "M5.5 3.5v9M10.5 3.5v9",
  people: "M6 7.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM1.5 13.5c0-2.5 2-4 4.5-4s4.5 1.5 4.5 4M10.5 2.8a2.5 2.5 0 0 1 0 4.5M12 9.8c1.6.5 2.5 1.8 2.5 3.7",
  play: "M5.5 3.75v8.5L12 8z",
  plus: "M8 3.5v9M3.5 8h9",
  resources: "M8 1.8 13.5 5v6L8 14.2 2.5 11V5zM2.7 5.1 8 8.2l5.3-3.1M8 8.2V14",
  search: "M7 12A5 5 0 1 0 7 2a5 5 0 0 0 0 10zM10.7 10.7 14 14",
  settings: "M2 5h6M12 5h2M2 11h2M8 11h6M10 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM6 13a2 2 0 1 0 0-4 2 2 0 0 0 0 4z",
  stop: "M4.25 4.25h7.5v7.5h-7.5z",
  up: "M8 12.5v-9M4.25 7.25 8 3.5l3.75 3.75",
  updown: "m5.5 6 2.5-2.5L10.5 6M5.5 10 8 12.5 10.5 10",
  user: "M8 8a2.8 2.8 0 1 0 0-5.6A2.8 2.8 0 0 0 8 8zM2.8 14c0-2.7 2.3-4.2 5.2-4.2s5.2 1.5 5.2 4.2",
};

export const ICON_NAMES = Object.keys(PATHS);

/** A decorative icon. Unknown names render nothing. */
export function Icon({ name, className = "" }) {
  const shape = PATHS[name];
  if (!shape) return null;
  return (
    <svg
      className={["icon", className].filter(Boolean).join(" ")}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={shape} />
    </svg>
  );
}
