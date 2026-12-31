// Formatting shared by pages. Words, not engine jargon (design README, Words).

const money = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export function formatMoney(amount) {
  return money.format(Number(amount) || 0);
}

/** "merge_approval" -> "Merge approval". */
export function humanize(identifier) {
  if (!identifier) return "";
  const words = String(identifier).replace(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** "the test machine" -> "The test machine": words at the start of a line. */
export function upperFirst(words) {
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function shortSha(sha) {
  return sha ? String(sha).slice(0, 7) : "";
}

export function plural(count, one, many = `${one}s`) {
  return `${count} ${count === 1 ? one : many}`;
}

/** "1st", "2nd", "11th": a place in an order, counted from 1. */
export function ordinal(place) {
  const teen = place % 100 >= 11 && place % 100 <= 13;
  return `${place}${teen ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[place % 10] ?? "th")}`;
}

const dayMonth = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const dayMonthYear = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });

/** "11 Nov", with the year when it is not this year's. Empty for no date. */
export function formatDay(timestamp, now = new Date()) {
  if (!timestamp) return "";
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return "";
  return date.getFullYear() === now.getFullYear() ? dayMonth.format(date) : dayMonthYear.format(date);
}

const dayMonthTime = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const dayMonthYearTime = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

/** "11 Nov, 14:02", with the year when it is not this year's. Empty for no date. */
export function formatDayTime(timestamp, now = new Date()) {
  if (!timestamp) return "";
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return "";
  return date.getFullYear() === now.getFullYear() ? dayMonthTime.format(date) : dayMonthYearTime.format(date);
}

const hourMinute = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });

/** "14:02": the time of day, where the day is said elsewhere. Empty for no date. */
export function formatTime(timestamp) {
  if (!timestamp) return "";
  const date = new Date(timestamp);
  return Number.isNaN(date.getTime()) ? "" : hourMinute.format(date);
}

/** The day a moment falls on where the reader is, as a key: "2026-12-26". Empty for no date. */
export function dayOf(timestamp) {
  const date = new Date(timestamp ?? NaN);
  if (Number.isNaN(date.getTime())) return "";
  const two = (number) => String(number).padStart(2, "0");
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;
}

/** "Today" or "Yesterday", or nothing for any other day. */
function nearDay(day, now) {
  if (day === dayOf(now)) return "Today";
  // The day before by the calendar, not 24 hours before: a day may have 23 or 25.
  return day === dayOf(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)) ? "Yesterday" : "";
}

const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "long" });
const dayFullMonth = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long" });

/** A day as the heading of what happened on it: "Today", "Yesterday", "Monday 21 December", with the year when it is not this year's. */
export function dayHeading(timestamp, now = new Date()) {
  const day = dayOf(timestamp);
  if (!day) return "";
  const date = new Date(timestamp);
  const year = date.getFullYear() === now.getFullYear() ? "" : ` ${date.getFullYear()}`;
  return nearDay(day, now) || `${weekday.format(date)} ${dayFullMonth.format(date)}${year}`;
}

/** "14:02" today, "Yesterday, 14:02", then "11 Nov, 14:02". Empty for no date. */
export function formatWhen(timestamp, now = new Date()) {
  const near = nearDay(dayOf(timestamp), now);
  if (!near) return formatDayTime(timestamp, now);
  return near === "Today" ? formatTime(timestamp) : `${near}, ${formatTime(timestamp)}`;
}

/** "14:02" today, "Yesterday", then "11 Nov": when something last happened, where a list has no room for more. */
export function formatNear(timestamp, now = new Date()) {
  const near = nearDay(dayOf(timestamp), now);
  return near === "Today" ? formatTime(timestamp) : near || formatDay(timestamp, now);
}

/** The same after another word: "10:42", "yesterday", "4 Dec". */
export const formatNearInline = (timestamp, now = new Date()) => formatNear(timestamp, now).replace(/^Yesterday$/, "yesterday");

/** How long something has gone on or waited: "8 min", "1 h 12 min", and from a day on since when ("Yesterday", "11 Nov"). */
export function formatSince(timestamp, now = new Date()) {
  const from = new Date(timestamp ?? NaN);
  if (Number.isNaN(from.getTime())) return "";
  const minutes = Math.max(0, Math.floor((now - from) / 60_000));
  if (minutes >= 24 * 60) return formatNear(timestamp, now);
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes} min`;
  return [`${Math.floor(minutes / 60)} h`, minutes % 60 ? `${minutes % 60} min` : ""].filter(Boolean).join(" ");
}

const clockTime = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

/** "14:02:07": the time of day, to the second. Empty for no date. */
export function formatClock(timestamp) {
  if (!timestamp) return "";
  const date = new Date(timestamp);
  return Number.isNaN(date.getTime()) ? "" : clockTime.format(date);
}

/** How long a step or a task took, in a list: "41 min", and seconds only for less than a minute. Empty for none. */
export function formatTook(milliseconds) {
  const seconds = (Number(milliseconds) || 0) / 1000;
  return seconds >= 1 ? formatDuration(seconds).replace(/^(\d+ min) \d+ s$/, "$1") : "";
}

/** A count as a person reads it: "1,599". */
export function formatCount(count) {
  return (Number(count) || 0).toLocaleString("en-US");
}

/** 28500 -> "28.5K", 1200000 -> "1.2M". */
export function formatTokens(count) {
  const value = Number(count) || 0;
  if (value >= 999_950) return `${(value / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1).replace(/\.0$/, "")}K`;
  return String(value);
}

/**
 * A duration in words a person reads at a glance: "0.4 s" and "7 s" (tenths
 * only under ten seconds), "4 min 22 s" under an hour, then "2 h 5 min".
 * Empty for no value.
 */
export function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || (typeof seconds === "string" && seconds.trim() === "") || Number.isNaN(Number(seconds))) {
    return "";
  }
  const value = Math.max(0, Number(seconds));
  if (value < 10) return `${value.toFixed(1).replace(/\.0$/, "")} s`;
  const whole = Math.round(value);
  if (whole < 60) return `${whole} s`;
  if (whole < 3600) {
    const minutes = Math.floor(whole / 60);
    const rest = whole % 60;
    return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
  }
  const minutes = Math.round(value / 60);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}
