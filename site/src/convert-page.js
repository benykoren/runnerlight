"use strict";
const el = id => document.getElementById(id);
const make = (tag, text, name) => {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (name) e.className = name;
  return e;
};
// `code` between backticks, and nothing else: the words of the file never become markup.
const words = (tag, text) => {
  const e = make(tag);
  text.split("`").forEach((part, i) => e.append(i % 2 ? make("code", part) : part));
  return e;
};
const EXAMPLE = `concurrent = 50

[[runners]]
  name = "ci-machines"
  url = "https://gitlab.example.com"
  token = "glrt-EXAMPLE"
  executor = "docker+machine"
  limit = 30
  [runners.docker]
    image = "alpine:3.22"
    privileged = true
    volumes = ["/cache"]
  [runners.cache]
    Type = "s3"
    Shared = true
    [runners.cache.s3]
      BucketName = "ci-cache"
      BucketLocation = "eu-west-1"
  [runners.machine]
    IdleCount = 2
    IdleTime = 1800
    MaxBuilds = 20
    MachineDriver = "amazonec2"
    MachineName = "ci-%s"
    MachineOptions = [
      "amazonec2-region=eu-west-1",
      "amazonec2-subnet-id=subnet-0a1b2c3d",
      "amazonec2-security-group=ci-machines",
      "amazonec2-instance-type=m5.xlarge",
      "amazonec2-private-address-only=true",
      "amazonec2-request-spot-instance=true",
      "amazonec2-spot-price=0.10",
      "amazonec2-tags=team,platform"
    ]
    [[runners.machine.autoscaling]]
      Periods = ["* * 8-18 * * mon-fri *"]
      IdleCount = 10
      IdleTime = 3600
      Timezone = "UTC"
`;

function save(name, text) {
  const a = make("a"), url = URL.createObjectURL(new Blob([text.trimEnd() + "\n"], {type: "text/plain"}));
  a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
async function copy(button, text) {
  try { await navigator.clipboard.writeText(text); button.textContent = "Copied"; }
  catch { button.textContent = "Could not copy. Select the text."; }
  setTimeout(() => { button.textContent = "Copy"; }, 2500);
}

function file(name, text, open) {
  const box = make("details", undefined, "file"), head = make("summary", name), row = make("div", undefined, "row");
  const one = make("button", "Copy", "small"), two = make("button", "Download", "small plain");
  one.type = two.type = "button";
  one.onclick = () => copy(one, text); two.onclick = () => save(name, text);
  row.append(one, two); box.append(head, row, make("pre", text)); box.open = open;
  return box;
}

function round() {
  const text = el("old").value, said = el("said");
  el("clear").hidden = !text; el("result").hidden = true; said.className = "";
  if (!text.trim()) { said.textContent = ""; return; }
  let r;
  try { r = Convert.convert(text); } catch (error) {
    said.className = "bad"; said.textContent = "This cannot be read as a config.toml. " + String(error.message || error).split("\n")[0]; return;
  }
  if (!r.moved) {
    said.textContent = r.others ? "No runner in this file uses Docker Machine. Its removal does not touch you." : "There is no [[runners]] part in this file.";
    return;
  }
  said.textContent = (r.moved === 1 ? "One runner converted." : r.moved + " runners converted.") +
    (r.others ? ` ${r.others} without Docker Machine left out: ${r.others === 1 ? "it stays" : "they stay"} as before.` : "");
  el("runners").replaceChildren(...r.runners.map(one => {
    const box = make("div", undefined, "runner"), list = make("ul");
    list.append(...one.notes.map(n => words("li", n)));
    box.append(make("h3", one.name), make("p", "Moved: " + one.moved.join("; ") + ".", "quiet"), list);
    return box;
  }));
  const names = Object.keys(r.files).sort((a, b) => (b === "config.toml") - (a === "config.toml") || a.localeCompare(b));
  el("files").replaceChildren(...names.map((n, i) => file(n, r.files[n], i === 0)));
  el("secret").textContent = "config.toml keeps what your old file held, such as cache keys, so treat it as a secret. The others hold none.";
  el("steps").replaceChildren(...r.steps.map(s => words("li", s.replace(" (see below)", ""))));
  el("image").hidden = !r.image; el("image-text").textContent = (r.image || "").replaceAll("`", "");
  el("result").hidden = false;
}

let timer;
el("old").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(round, 250); });
el("pick").onclick = () => el("file").click();
el("file").onchange = async () => { const f = el("file").files[0]; if (f) { el("old").value = await f.text(); el("file").value = ""; round(); } };
el("example").onclick = () => { el("old").value = EXAMPLE; round(); };
el("clear").onclick = () => { el("old").value = ""; round(); el("old").focus(); };
round();  // the browser may have kept the text over a reload
