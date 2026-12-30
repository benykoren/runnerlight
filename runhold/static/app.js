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
  unmet_prerequisites: "Something it needs was not ready"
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
  const few = 8;
  by("more").hidden = d.failed.length <= few;
  by("more").textContent = all ? "Show fewer" : "Show all " + d.failed.length;
  by("more").onclick = () => { all = !all; show(d); };
  table("failed", all ? d.failed : d.failed.slice(0, few), [["Job", job], ["Why", r => reason(r.reason)], ["Ran for", r => span(r.ran), true],
    ["Ended", r => span(d.now - r.finished_at) + " ago", true]], "No job failed.");
  table("projects", d.by_project, [["Project", r => r.project], ["Jobs", r => String(r.jobs), true], ["Failed", r => String(r.failed), true],
    ["Average wait", r => span(r.waited), true], ["Runner time", r => span(r.ran), true]], "No finished jobs yet.");
  by("advice-part").hidden = !d.advice && !d.looking_back;
  by("advice-words").textContent = d.advice ? d.advice.words : d.looking_back;
  const mark = (r, text) => make("span", text, r.size === d.advice.size ? "today" : "");
  table("advice", d.advice ? d.advice.table : [], [["Jobs at once", r => mark(r, r.size + (r.size === d.advice.size ? ", today" : ""))],
    ["95% of the jobs would wait up to", r => mark(r, r.text), true]], "");
  document.querySelector("#advice-part details").hidden = !d.advice || !d.advice.table.length;
  by("version").textContent = "Runhold " + d.version + ".";
}

async function round() {
  let next = 15;
  try {
    const answer = await fetch("/api/overview", {cache: "no-store"});
    if (answer.status === 401) { location.href = "/login"; return; }
    if (!answer.ok) throw new Error(answer.status);
    show(await answer.json());
  } catch (error) {
    by("verdict").textContent = "This page lost its connection to Runhold.";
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
    } catch (error) { problem.textContent = "Runhold does not answer. Try again."; }
  });
} else round();
