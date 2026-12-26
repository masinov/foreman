import { dayHeading, dayOf } from "../../ui/format";

// Activity is grouped by day (docs/design/look/README.md, "Words the drawings
// changed"): each day has its name, and a row its time of day.

/** `items`, in their order, as `[{ key, label, items }]`, one per day of `atOf(item)` where the reader is. */
export function byDay(items, atOf, now = new Date()) {
  const days = [];
  for (const item of items) {
    const at = atOf(item);
    const key = dayOf(at) || "unknown";
    const last = days[days.length - 1];
    if (last?.key === key) last.items.push(item);
    else days.push({ key, label: dayHeading(at, now) || "Time not on record", items: [item] });
  }
  return days;
}
