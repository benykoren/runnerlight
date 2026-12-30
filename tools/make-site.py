#!/usr/bin/env python3
"""Builds the public pages into dist/site: the product page, the converter and the demo.

  tools/make-site.py --repo https://github.com/you/runnerlight --email you@example.com

Each page is one file that needs nothing else, and says itself which scripts may run and that nothing may connect.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sys

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOP)
os.environ["TZ"] = "UTC"  # office hours in the demo are those of its own team

NOW = 1798640400  # Wednesday 30 December 2026, 14:20 UTC: a busy hour


def read(*path):
    with open(os.path.join(TOP, *path), encoding="utf-8") as handle:
        return handle.read()


def hashed(text):
    return "'sha256-%s'" % base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def page(html, styles=(), scripts=()):
    """One file, with a policy that allows exactly these styles and scripts and no connection at all."""
    for text in scripts:
        assert "</script" not in text.lower() and "<!--" not in text
    for text in re.findall(r"<style>(.*?)</style>", html, re.S):
        styles = list(styles) + [text]
        html = html.replace("<style>%s</style>" % text, "<!--STYLE-->", 1)
    policy = "default-src 'none'; style-src %s; script-src %s; img-src 'self' data:; base-uri 'none'; form-action 'none'" % (
        " ".join(map(hashed, styles)), " ".join(map(hashed, scripts)) or "'none'")
    html = html.replace("<!--STYLE-->", "\n".join("<style>%s</style>" % s for s in styles))
    html = html.replace("<!--SCRIPT-->", "\n".join("<script>%s</script>" % s for s in scripts))
    return html.replace('<meta charset="utf-8">', '<meta charset="utf-8">\n<meta http-equiv="Content-Security-Policy" content="%s">' % policy, 1)


def demo_page(repo):
    import time
    time.tzset()
    from runnerlight import demo, report, web
    settings = demo.config(0)
    try:
        watcher = demo.watcher(settings, NOW)
        watcher.look(NOW)
        seen = web.overview(settings, watcher.store, watcher, NOW)
        week = report.text(watcher.store, NOW, seen["advice"], seen["cost"]).split("\n", 1)
        watcher.store.close()
    finally:
        shutil.rmtree(settings.data_dir)
    html = read("runnerlight", "static", "index.html")

    def change(old, new):
        nonlocal html
        assert html.count(old) == 1, old
        html = html.replace(old, new)

    change('<link rel="stylesheet" href="/app.css">', "<!--STYLE-->")
    change('<script src="/app.js" defer></script>\n', "")
    change("<title>Runnerlight</title>", "<title>Runnerlight demo: GitLab CI runners you can see into</title>\n"
           '<meta name="description" content="The Runnerlight dashboard with made-up jobs: why jobs wait, how many runners you need, and what empty ones cost.">')
    change('<body>\n', '<body>\n<p class="made-up"><span>A demo with made-up jobs. Yours would show your own GitLab.</span> '
           '<a href="index.html">What is Runnerlight?</a> <a href="convert.html">Leaving Docker Machine?</a> <a href="%s">GitHub</a></p>\n' % repo)
    change('<a href="/report.txt">Weekly report</a>', '<a href="#report">Weekly report</a>')
    html = re.sub(r'  <form method="post" action="/logout">.*?</form>\n', "", html)
    change("</main>", '  <section id="report"><h2>The weekly report, as it goes to your chat or mail</h2><pre>CI runners, one week\n%s</pre></section>\n</main>' % (
        week[1].replace("&", "&amp;").replace("<", "&lt;")))
    change("<span>Everything here stays on this machine.</span>", "")
    change("</body>", "<!--SCRIPT-->\n</body>")
    style = (".made-up{display:flex;flex-wrap:wrap;gap:2px 18px;margin:0;padding:9px 20px;background:var(--ink);color:var(--ground);font-size:14px}"
             ".made-up span{margin-right:auto}#report pre{background:var(--sheet);border:1px solid var(--line);border-radius:8px;padding:14px;"
             "overflow-x:auto;font:13px/1.6 ui-monospace,Menlo,Consolas,monospace;margin:0}")
    data = "const DEMO = %s;" % json.dumps(seen, separators=(",", ":")).replace("<", "\\u003c")
    return page(html, [read("runnerlight", "static", "app.css") + style], [data, read("site", "src", "demo.js"), read("runnerlight", "static", "app.js")])


def build(repo, email, out):
    pages = {
        "index.html": page(read("site", "src", "index.html")),
        "convert.html": page(read("site", "src", "convert.html"), [read("site", "src", "pages.css")],
                             [read("site", "src", name) for name in ("toml.js", "convert.js", "convert-page.js")]),
        "demo.html": demo_page(repo)}
    os.makedirs(out, exist_ok=True)
    for name, text in pages.items():
        text = text.replace("REPO_URL", repo).replace("CONTACT_EMAIL", email)
        if name == "index.html":
            text = text.replace("VERSION", read("VERSION").strip())
        with open(os.path.join(out, name), "w", encoding="utf-8") as handle:
            handle.write(text)
    shutil.copy(os.path.join(TOP, "site", "dashboard.png"), out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--out", default=os.path.join(TOP, "dist", "site"))
    given = parser.parse_args()
    if not re.fullmatch(r"https://[^\s\"'<>]+", given.repo) or not re.fullmatch(r"[^\s\"'<>@?&]+@[^\s\"'<>@?&]+", given.email):
        parser.error("--repo is an https:// address and --email a mail address")
    build(given.repo, given.email, given.out)
    print(given.out)
