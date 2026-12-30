"use strict";
const by = id => document.getElementById(id);
const make = (tag, text, name) => {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (name) e.className = name;
  return e;
};
const span = s => {
  if (s === null || s === undefined) return "–";
  s = Math.max(0, Math.round(s));
  if (s < 60) return s + " s";
  const m = Math.floor(s / 60);
  if (m < 60) return m + " min";
  return Math.floor(m / 60) + " h " + String(m % 60).padStart(2, "0") + " min";
};
const money = (sign, v) => sign + (v && v < 10 ? v.toFixed(2) : Math.round(v).toLocaleString("en-US"));
const count = (n, one, many) => n + " " + (n === 1 ? one : many);
const link = (text, url) => {
  if (!/^https?:\/\//.test(url || "")) return make("span", text);
  const a = make("a", text);
  a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
  return a;
};
const REASONS = {
  script_failure: "The job's own script failed", runner_system_failure: "The runner itself failed",
  stuck_or_timeout_failure: "No runner took it in time", job_execution_timeout: "Ran past its time limit",
  runner_unsupported: "The runner is too old for it", scheduler_failure: "GitLab could not schedule it",
  missing_dependency_failure: "An artifact it needs is missing", api_failure: "GitLab's API failed",
  unmet_prerequisites: "Something it needs was not ready",
  runner_configuration_error: "The runner could not start it: check the image's name", image_pull_failure: "Its image could not be pulled",
  job_router_failure: "GitLab could not hand it to a runner", data_integrity_failure: "GitLab found its data broken"
};
const reason = r => REASONS[r] || (r ? r.replaceAll("_", " ") : "–");

// columns: [heading, row => text or element, is a number]
function table(where, rows, columns, empty) {
  const box = by(where);
  if (!rows.length) { box.replaceChildren(make("p", empty, "empty")); return; }
  const t = make("table"), head = make("tr"), body = make("tbody");
  for (const [name, , number] of columns) { const th = make("th", name, number ? "n" : ""); th.scope = "col"; head.append(th); }
  for (const row of rows) {
    const tr = make("tr");
    for (const [, cell, number] of columns) {
      const td = make("td", undefined, number ? "n" : ""), got = cell(row);
      td.append(...(Array.isArray(got) ? got : [got]));
      tr.append(td);
    }
    body.append(tr);
  }
  const thead = make("thead"); thead.append(head); t.append(thead, body);
  const wrap = make("div", undefined, "table"); wrap.append(t); box.replaceChildren(wrap);
}
const job = r => {
  const out = [link(r.name, r.url), make("small", r.project + " · " + r.ref)];
  if (r.note) out.push(make("small", r.note, "note"));
  return out;
};

function verdict(d, waiting, late) {
  if (!d.checked_at && !d.problem) return "Reading GitLab…";
  if (d.problem) return "GitLab cannot be read right now.";
  const down = d.runners.filter(r => !r.up).length;
  if (down) return count(down, "runner does", "runners do") + " not answer.";
  if (late) return count(late, "job has", "jobs have") + " waited more than " + d.waiting_minutes + " min.";
  if (waiting) return count(waiting, "job is", "jobs are") + " waiting, none for long.";
  return "Nothing is waiting.";
}

const NS = "http://www.w3.org/2000/svg";
const shape = (name, attributes, text) => {
  const e = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attributes)) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  return e;
};
const day = (at, more) => new Date(at * 1000).toLocaleDateString("en-GB", {weekday: "short", ...more});
const few = v => String(Math.round(v * 10) / 10);

let loaded = [];
function drawLoad() {
  const box = by("load"), wide = box.clientWidth, high = 170, foot = 20, head = 16;
  if (!loaded.length || !wide) return;
  const top = Math.max(1, ...loaded.map(h => Math.max(h.busy, h.places))), first = loaded[0].at, count = loaded.length;
  const x = i => i * wide / count, y = v => head + (high - foot - head) * (1 - v / top);
  // Steps, not a curve: each value is the average of one whole hour.
  const steps = (value, use) => loaded.map((h, i) => use(h) && value(h) ? `M${x(i)} ${y(0)}V${y(value(h))}H${x(i + 1) + .3}V${y(0)}Z` : "").join("");
  const svg = shape("svg", {viewBox: `0 0 ${wide} ${high}`, role: "img", "aria-label": "Busy places in each hour of the last seven days. The numbers by day are below."});
  svg.append(shape("path", {class: "places", d: steps(h => h.places, () => true)}),
    shape("path", {class: "busy", d: steps(h => h.busy, h => h.measured)}), shape("path", {class: "known", d: steps(h => h.busy, h => !h.measured)}));
  let labelled = -99;
  loaded.forEach((h, i) => {
    if (new Date(h.at * 1000).getHours() !== 0) return;
    svg.append(shape("line", {class: "day", x1: x(i), x2: x(i), y1: head, y2: high - foot}));
    if (x(i) - labelled > 34 && x(i) < wide - 26) { svg.append(shape("text", {x: x(i) + 3, y: high - 5}, day(h.at))); labelled = x(i); }
  });
  svg.append(shape("text", {x: 0, y: 11}, few(top) + (top === 1 ? " place" : " places")));
  const at = shape("line", {class: "at", y1: head, y2: high - foot, visibility: "hidden"});
  svg.append(at);
  const tip = by("load-tip"), quiet = "Point at an hour to see its numbers.";
  tip.textContent = quiet;
  const point = event => {
    const i = Math.min(count - 1, Math.max(0, Math.floor((event.clientX - svg.getBoundingClientRect().left) / wide * count))), h = loaded[i];
    at.setAttribute("x1", x(i + .5)); at.setAttribute("x2", x(i + .5)); at.setAttribute("visibility", "visible");
    tip.textContent = `${day(h.at, {day: "numeric", month: "short"})}, ${String(new Date(h.at * 1000).getHours()).padStart(2, "0")}:00. ${few(h.busy)}${h.places ? " of " + few(h.places) : ""} places had a job, on average.`;
  };
  svg.addEventListener("pointermove", point); svg.addEventListener("pointerdown", point);
  svg.addEventListener("pointerleave", () => { at.setAttribute("visibility", "hidden"); tip.textContent = quiet; });
  box.replaceChildren(svg);
}
if (by("load")) new ResizeObserver(drawLoad).observe(by("load"));

function showLoad(hours) {
  by("load-part").hidden = !hours.length;
  by("key-known").hidden = hours.every(h => h.measured);
  // Every 15 seconds the same hours come again: do not take the graph away under somebody's finger.
  if (JSON.stringify(hours) === JSON.stringify(loaded)) return;
  loaded = hours;
  drawLoad();
  const days = new Map();
  for (const h of hours) { const k = new Date(h.at * 1000).toDateString(); days.set(k, [...(days.get(k) || []), h]); }
  const mean = (list, key) => list.reduce((sum, h) => sum + h[key], 0) / list.length;
  table("days", [...days.values()], [["Day", d => day(d[0].at, {day: "numeric", month: "short"})],
    ["Busy, average", d => few(mean(d, "busy")), true], ["Busiest hour", d => few(Math.max(...d.map(h => h.busy))), true],
    ["Places", d => mean(d, "places") ? few(mean(d, "places")) : "–", true]], "");
}

let all = false;
function show(d) {
  const waiting = d.open.filter(j => j.status === "pending"), running = d.open.filter(j => j.status === "running");
  const waited = j => d.now - (j.waiting_since || d.now), isLate = j => waited(j) >= d.waiting_minutes * 60;
  by("verdict").textContent = verdict(d, waiting.length, waiting.filter(isLate).length);
  const why = d.problem || (waiting.length && d.why_waiting ? d.why_waiting : "");
  by("why").textContent = why ? why[0].toUpperCase() + why.slice(1) + "." :
    d.day.jobs ? "In the last 24 hours: " + count(d.day.jobs, "job", "jobs") + ", " + d.day.failed + " failed. Half of them waited " +
      span(d.day.wait_median) + " or less; 95% waited " + span(d.day.wait_p95) + " or less." : "";
  by("checked").textContent = d.checked_at ? "Read " + span(d.now - d.checked_at) + " ago · " + count(d.projects, "project", "projects") : "";
  by("notes").replaceChildren(
    ...d.alerts.filter(a => a.kind !== "waiting").map(a => { const li = make("li", undefined, "bad"); li.append(link(a.text, a.url)); return li; }),
    ...d.warnings.map(w => make("li", w)));
  by("licence").textContent = d.licence.notice || (d.licence.paid ? "Licensed to " + d.licence.name + " until " + d.licence.until + "." : "");

  by("sites-part").hidden = !d.sites.length;
  table("sites", d.sites, [["Site", r => link(r.name, r.url)],
    ["State", r => !r.up ? make("span", "Does not answer", "failed") : r.problem ? make("span", "Cannot read GitLab", "failed") :
      r.runners_down ? make("span", count(r.runners_down, "runner", "runners") + " down", "failed") :
      r.late ? make("span", count(r.late, "job waits", "jobs wait") + " too long", "late") : "Fine"],
    ["Waiting", r => r.up ? String(r.waiting) : "–", true], ["Running", r => r.up ? String(r.running) : "–", true],
    ["Failed, 24 h", r => r.up ? r.failed_day + " of " + r.jobs_day : "–", true]], "");

  by("runners-part").hidden = !d.runners.length;
  by("runners").replaceChildren(...d.runners.map(r => {
    const box = make("div", undefined, "runner"), slots = make("div", undefined, "slots");
    box.append(make("span", new URL(r.url).host + (r.version ? " · version " + r.version : ""), "url"),
      make("span", r.up ? r.running + " of " + (r.concurrent ?? "?") + " busy" + (r.machines === null ? "" : " · " + count(r.machines, "cloud machine", "cloud machines")) : "Does not answer", r.up ? "quiet" : "failed"));
    if (r.up && r.concurrent && r.concurrent <= 200) {
      slots.setAttribute("aria-hidden", "true");
      for (let i = 0; i < r.concurrent; i++) slots.append(make("i", undefined, i < r.running ? "on" : ""));
      box.append(slots);
    }
    return box;
  }));

  by("n-waiting").textContent = waiting.length; by("n-running").textContent = running.length; by("n-failed").textContent = d.day.failed;
  table("waiting", waiting, [["Job", job], ["Tags", r => r.tags || "none"],
    ["Waiting for", r => make("span", span(waited(r)), isLate(r) ? "late" : ""), true]], "No job is waiting for a runner.");
  table("running", running, [["Job", job], ["Runner", r => r.runner || "–"],
    ["Running for", r => span(r.started_at ? d.now - r.started_at : null), true]], "No job is running.");
  const short = 8;
  by("more").hidden = d.failed.length <= short;
  by("more").textContent = all ? "Show fewer" : "Show all " + d.failed.length;
  by("more").onclick = () => { all = !all; show(d); };
  table("failed", all ? d.failed : d.failed.slice(0, short), [["Job", job], ["Why", r => reason(r.reason)], ["Ran for", r => span(r.ran), true],
    ["Ended", r => span(d.now - r.finished_at) + " ago", true]], "No job failed.");
  showLoad(d.load);
  const priced = d.cost && Object.keys(d.cost.projects).length;
  by("cost-part").hidden = !d.cost; by("cost-hint").hidden = !!d.cost;
  by("cost-words").textContent = d.cost ? d.cost.words : "";
  by("cost-more").textContent = d.cost ? [d.cost.change, d.cost.note].filter(Boolean).join(" ") : "";
  table("projects", d.by_project, [["Project", r => r.project], ["Jobs", r => String(r.jobs), true], ["Failed", r => String(r.failed), true],
    ["Average wait", r => span(r.waited), true], ["Runner time", r => span(r.ran), true],
    ...(priced ? [["Cost", r => money(d.cost.currency, d.cost.projects[r.project_id] || 0), true]] : [])], "No finished jobs yet.");
  by("advice-part").hidden = !d.advice && !d.looking_back;
  by("advice-words").textContent = d.advice ? d.advice.words : d.looking_back;
  const mark = (r, text) => make("span", text, r.size === d.advice.size ? "today" : "");
  table("advice", d.advice ? d.advice.table : [], [["Jobs at once", r => mark(r, r.size + (r.size === d.advice.size ? ", today" : ""))],
    ["95% of the jobs would wait up to", r => mark(r, r.text), true]], "");
  document.querySelector("#advice-part details").hidden = !d.advice || !d.advice.table.length;
  by("version").textContent = "Runnerlight " + d.version + ".";
}

async function round() {
  let next = 15;
  try {
    const answer = await fetch("/api/overview", {cache: "no-store"});
    if (answer.status === 401) { location.href = "/login"; return; }
    if (!answer.ok) throw new Error(answer.status);
    show(await answer.json());
  } catch (error) {
    by("verdict").textContent = "This page lost its connection to Runnerlight.";
    by("why").textContent = "What is shown below may be old. Trying again.";
    next = 5;
  }
  setTimeout(round, next * 1000);
}

if (by("login")) {
  const no = new URLSearchParams(location.search).get("no");
  if (no) by("login-problem").textContent = "Not signed in: " + no + ".";
  fetch("/api/door").then(a => a.json()).then(d => { by("sso").hidden = !d.sso; }).catch(() => {});
  by("login").addEventListener("submit", async event => {
    event.preventDefault();
    const problem = by("login-problem");
    problem.textContent = "";
    try {
      const answer = await fetch("/login", {method: "POST", body: new URLSearchParams({password: by("password").value})});
      if (answer.ok) location.href = "/"; else problem.textContent = (await answer.json()).error;
    } catch (error) { problem.textContent = "Runnerlight does not answer. Try again."; }
  });
} else round();
