// Activity is grouped by day (docs/design/look/README.md, "Words the drawings
// changed"): each day has its name, and a row its time of day.

const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long" });
const withYear = new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric" });

const dayKey = (date) => `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`;

/** "Today", "Yesterday", "Monday 21 December", with the year when it is not this year's. */
function dayName(date, now) {
  if (dayKey(date) === dayKey(now)) return "Today";
  if (dayKey(date) === dayKey(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1))) return "Yesterday";
  return (date.getFullYear() === now.getFullYear() ? weekday : withYear).format(date).replace(",", "");
}

/** `items`, in their order, as `[{ key, label, items }]`, one per day of `atOf(item)`. */
export function byDay(items, atOf, now = new Date()) {
  const days = [];
  for (const item of items) {
    const date = new Date(atOf(item) ?? NaN);
    const known = !Number.isNaN(date.getTime());
    const key = known ? dayKey(date) : "unknown";
    const last = days[days.length - 1];
    if (last?.key === key) last.items.push(item);
    else days.push({ key, label: known ? dayName(date, now) : "Time not on record", items: [item] });
  }
  return days;
}
