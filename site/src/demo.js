"use strict";
// The page asks for its numbers as the installed one does, and gets these. They move on by whole weeks, so that
// days of the week and office hours stay right.
{
  const weeks = 7 * 86400 * Math.floor((Date.now() / 1000 - DEMO.now) / (7 * 86400));
  const TIMES = new Set(["now", "checked_at", "at", "waiting_since", "started_at", "finished_at", "opened_at", "updated_at"]);
  const moved = JSON.stringify(DEMO, (key, value) => TIMES.has(key) && typeof value === "number" ? value + weeks : value);
  window.fetch = async () => new Response(moved, {headers: {"Content-Type": "application/json"}});
}
