#!/usr/bin/env python3
"""Status page for the FreeFanRadio Pi checker: http://<pi-address>:8080/

Shows the changes the Pi made (or would make, during the trial) with an Undo button, the questions waiting
for an answer, the last round, your site's stations and the candidate streams, each with its last transcript
and a 30-second clip you can play to judge it yourself.
"""
import html
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import updates
from checker import load_config, open_db

CFG = load_config()
COLORS = {"GAME": "#2E9E5B", "MAYBE": "#C98A12", "BLOCKED": "#D52B1E", "OTHER": "#55575E", "SILENT": "#55575E",
          "DOWN": "#8A2A22"}


def db():
    c = sqlite3.connect(os.path.join(CFG["data_dir"], "checks.db"), timeout=10)
    c.row_factory = sqlite3.Row
    return c


def ago(ts):
    try:
        d = datetime.now(timezone.utc) - datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return ""
    m = int(d.total_seconds() // 60)
    if m < 1:
        return "just now"
    if m < 60:
        return f"{m} min ago"
    if m < 48 * 60:
        return f"{m // 60} h ago"
    return f"{m // 1440} days ago"


def badge(v):
    v = v or ""
    return f'<span class="b" style="background:{COLORS.get(v, "#3A3B41")}">{html.escape(v or "—")}</span>'


def row_html(c, r):
    hist = c.execute("SELECT ts, verdict, game, detail, text FROM checks WHERE key=? ORDER BY id DESC LIMIT 6",
                     (r["key"],)).fetchall()
    clip = (f'<audio controls preload="none" src="/clips/{html.escape(r["clip"])}"></audio>' if r["clip"] else "")
    history = "".join(
        f'<li>{badge(h["verdict"])} <span class="m">{ago(h["ts"])} · {html.escape(h["game"] or "")} · '
        f'{html.escape(h["detail"] or "")}</span><br>{html.escape(h["text"] or "")}</li>' for h in hist)
    ev = (f'<p class="ev">Heard during {html.escape(r["evidence_game"] or "")}: '
          f'“{html.escape((r["evidence"] or "")[:300])}”</p>' if r["evidence"] else "")
    return f"""<details class="row" data-v="{html.escape(r['best'] or '')}">
<summary>{badge(r['best'])}<span class="st">{html.escape(r['station'])}</span>
<span class="m">{html.escape(r['team'])} · {html.escape(r['league'])} · last {html.escape(r['verdict'] or '')}
{ago(r['last_ts'])} · tries {r['tries']}</span></summary>
<div class="body">{clip}{ev}<p class="m">Stream: <a href="{html.escape(r['url'] or '')}">{html.escape((r['url'] or '')[:90])}</a></p>
<ul class="h">{history}</ul></div></details>"""


TYPE = {"add": ("ADDED", "#2E9E5B"), "back": ("BACK", "#2E9E5B"), "up": ("BACK", "#2E9E5B"), "heard": ("VALID", "#2E9E5B"),
        "blocked": ("BLOCKED", "#D52B1E"), "off": ("REMOVED", "#8A2A22"), "down": ("HIDDEN", "#8A2A22"), "ask": ("?", "#C98A12")}
STATUS = {"trial": "trial, not published", "queued": "waiting to be published", "published": "published",
          "undone": "undone", "kept": "you kept it"}


def button(action, label, cid="", cls=""):
    return (f'<form method="post" action="/{action}"><input type="hidden" name="id" value="{cid}">'
            f'<button class="{cls}">{label}</button></form>')


def heard_text(c, ch):
    r = c.execute("SELECT ts, game, text, verdict FROM checks WHERE slug=? AND station=? AND ts<=? ORDER BY id DESC LIMIT 1",
                  (ch["slug"], ch["station"], ch["ts"])).fetchone() if ch["slug"] else None
    if not r:            # a new station has another name before it is added ("KAKS 99.5 FM")
        r = c.execute("SELECT ts, game, text, verdict FROM checks WHERE slug=? AND station LIKE ? AND verdict='GAME' AND ts<=? "
                      "ORDER BY id DESC LIMIT 1", (ch["slug"], (ch["station"] or "?").split()[0] + "%", ch["ts"])).fetchone()
    return f'<p class="ev">{html.escape(r["game"] or "")}: “{html.escape((r["text"] or r["verdict"] or "")[:260])}”</p>' if r else ""


def changes_html(c, message=""):
    m = updates.mode(c)
    out = [f'<p class="ev">{html.escape(message)}</p>'] if message else []
    connected = bool(updates.token(CFG))
    if m == "trial":
        n = c.execute("SELECT COUNT(*) FROM changes WHERE status='trial'").fetchone()[0]
        out.append(f'<p><b>Trial.</b> Nothing is published. Undo what you disagree with, then turn on automatic updates: '
                   f'the {n} change(s) left below go on the site.</p>' +
                   (button("live", "Turn on automatic updates", cls="go") if connected else
                    '<p class="m">To turn it on, first connect the Pi to GitHub (see the README).</p>'))
    elif m == "live":
        out.append('<p><b>Automatic updates are on.</b></p>' + button("pause", "Pause"))
    else:
        out.append('<p><b>Paused.</b> The checks go on, nothing changes on the site.</p>' + button("live", "Turn on again", cls="go"))
    fails = int(updates.setting(c, "publish_failures", 0))
    if fails:
        out.append(f'<p class="ev bad">Publishing to GitHub failed {fails} time(s). The Pi keeps trying.</p>')
    for ch in c.execute("SELECT * FROM changes WHERE status='asked' ORDER BY id"):
        out.append(f'<div class="row"><span class="b" style="background:#C98A12">QUESTION</span>'
                   f'{html.escape(updates.describe(ch))}{heard_text(c, ch)}'
                   f'<div class="act">{button("keep", "Keep it", ch["id"])}{button("remove", "Remove it", ch["id"])}</div></div>')
    rows = c.execute("SELECT * FROM changes WHERE status!='asked' AND type!='ask' ORDER BY id DESC LIMIT 60").fetchall()
    for ch in rows:
        label, color = TYPE[ch["type"]]
        act = button("undo", "Undo", ch["id"]) if ch["status"] in updates.ACTIVE else ""
        out.append(f'<div class="row{" off" if ch["status"] == "undone" else ""}"><div class="line"><div>'
                   f'<span class="b" style="background:{color}">{label}</span>{html.escape(updates.describe(ch))}'
                   f'<br><span class="m">{ago(ch["ts"])} · {STATUS.get(ch["status"], "")}</span></div>{act}</div>'
                   f'{heard_text(c, ch)}</div>')
    if not rows:
        out.append('<p class="m">No change yet. A station needs two checks before the Pi decides.</p>')
    return "".join(out)


def watch_html(c):
    """Per day: which game each watched station carried, or none."""
    rows = c.execute("SELECT * FROM checks WHERE kind='watch' AND role IS NOT NULL ORDER BY id DESC LIMIT 600").fetchall()
    days = {}
    for r in rows:
        days.setdefault(updates.game_day(r["ts"]), {}).setdefault(r["station"], []).append(r)
    out = []
    for day, by in list(days.items())[:10]:
        lines = []
        for st, rs in sorted(by.items()):
            games = {}
            for r in rs:
                if r["verdict"] == "GAME":
                    games.setdefault(r["game_label"], []).append(r)
            if games:
                what = ", ".join(f"<b>{html.escape(g)}</b> ({'sure' if updates.confirmed(x[::-1]) else 'heard once'})"
                                 for g, x in games.items())
            else:
                what = f"no game heard ({len(rs)} check{'s' if len(rs) > 1 else ''})"
            lines.append(f"<li>{html.escape(st)}: {what}</li>")
        out.append(f'<div class="row">{datetime.strptime(day, "%Y-%m-%d").strftime("%A, %B %-d")}<ul class="live">{"".join(lines)}</ul></div>')
    return "".join(out)


def page(query):
    show = (query.get("v") or [""])[0].upper()
    with db() as c:
        last = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        site = c.execute("SELECT * FROM stations WHERE kind='site' ORDER BY (verdict IN ('BLOCKED','DOWN')) DESC, "
                         "league, team").fetchall()
        q = "SELECT * FROM stations WHERE kind='candidate'"
        args = ()
        if show:
            q += " AND best=?"
            args = (show,)
        cands = c.execute(q + " ORDER BY CASE best WHEN 'GAME' THEN 0 WHEN 'MAYBE' THEN 1 ELSE 2 END, "
                          "last_ts DESC", args).fetchall()
        counts = dict(c.execute("SELECT best, COUNT(*) FROM stations WHERE kind='candidate' GROUP BY best").fetchall())
        live = json.loads(last["live"]) if last and last["live"] else []
        changes = changes_html(c, (query.get("msg") or [""])[0][:200])
        site_html = "".join(row_html(c, r) for r in site) or '<p class="m">No site station checked yet.</p>'
        watch = c.execute("SELECT * FROM stations WHERE kind='watch' ORDER BY station").fetchall()
        watch_part = watch_html(c) + "".join(row_html(c, r) for r in watch) or \
            '<p class="m">Nothing yet. The check starts with the next NFL game.</p>'
        cand_html = "".join(row_html(c, r) for r in cands[:300]) or '<p class="m">Nothing here yet.</p>'
    chips = "".join(
        f'<a class="chip{" on" if show == v else ""}" href="/?v={v}">{v.title()} {counts.get(v, 0)}</a>'
        for v in ("GAME", "MAYBE", "BLOCKED", "OTHER", "SILENT", "DOWN"))
    run = (f"Last round {ago(last['ts'])}: {last['checked']} of {last['jobs']} streams checked in {last['secs']} s."
           if last else "No round yet.")
    live_html = "".join(f"<li>{html.escape(g)}</li>" for g in live) or "<li>No game live at the last round.</li>"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="120">
<title>FreeFanRadio Pi checker</title><style>
body{{margin:0;background:#111214;color:#F5F5F2;font:16px/1.45 Inter,system-ui,sans-serif}}
main{{max-width:900px;margin:0 auto;padding:16px}} h1{{font-size:26px;margin:8px 0}} h2{{font-size:19px;margin:28px 0 8px;color:#C9CAC6}}
a{{color:#F5F5F2}} .m{{color:#A9AAA6;font-size:14px}} .b{{display:inline-block;min-width:64px;text-align:center;font-size:11px;
font-weight:700;letter-spacing:.5px;padding:3px 6px;border-radius:5px;margin-right:8px}}
.row{{background:#1C1D21;border-radius:12px;margin:8px 0;padding:10px 12px}} summary{{cursor:pointer;list-style:none}}
.st{{font-weight:600;margin-right:8px}} .body{{margin-top:10px}} audio{{width:100%;margin:6px 0}}
.ev{{background:#16301F;border-radius:8px;padding:8px;font-size:14px}} .h{{padding-left:18px;font-size:14px}} .h li{{margin:6px 0}}
.chip{{display:inline-block;padding:6px 12px;border-radius:16px;background:#2A2B31;text-decoration:none;margin:0 6px 6px 0;font-size:14px}}
form{{display:inline}} button{{font:600 14px Inter,system-ui,sans-serif;min-height:40px;padding:0 16px;border:0;border-radius:20px;
background:#2A2B31;color:#F5F5F2;cursor:pointer}} button.go{{background:#F5F5F2;color:#111214}} .line{{display:flex;gap:12px;
justify-content:space-between;align-items:center}} .act{{display:flex;gap:8px;margin-top:8px}} .off{{opacity:.5}} .bad{{background:#3A1614}}
.chip.on{{background:#F5F5F2;color:#111214}} ul.live{{margin:4px 0;padding-left:18px}}
</style></head><body><main>
<h1>FreeFanRadio Pi checker</h1><p class="m">{run} The page refreshes every 2 minutes.</p>
<ul class="live">{live_html}</ul>
<h2>Changes to the site</h2>{changes}
<h2>National NFL games on TSN radio</h2><p class="m">Only for your information: the Pi doesn't change the site for these.</p>{watch_part}
<h2>Your site's stations</h2>{site_html}
<h2>Candidate streams from free-sportsradio.com</h2>
<p><a class="chip{' on' if not show else ''}" href="/">All</a>{chips}</p>{cand_html}
<p class="m">GAME = play-by-play heard and a team named. MAYBE = sounds like the sport, no team named: play the clip.
Reports: <a href="/reports/stations.csv">stations.csv</a> · <a href="/reports/stations.json">stations.json</a> ·
<a href="/reports/new-game-stations.md">new-game-stations.md</a></p>
</main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlsplit(self.path)
        m = re.fullmatch(r"/(clips|reports)/([\w.-]+)", u.path)
        if m:
            path = os.path.join(CFG["data_dir"], m.group(1), m.group(2))
            if not os.path.isfile(path):
                return self.send(404, b"not found", "text/plain")
            ctype = {"ogg": "audio/ogg", "csv": "text/csv", "json": "application/json",
                     "md": "text/plain; charset=utf-8"}.get(path.rsplit(".", 1)[-1], "application/octet-stream")
            return self.send(200, open(path, "rb").read(), ctype)
        if u.path == "/":
            try:
                body = page(parse_qs(u.query)).encode("utf-8")
            except sqlite3.OperationalError:
                body = b"<p>No data yet: the first round has not run.</p>"
            return self.send(200, body, "text/html; charset=utf-8")
        self.send(404, b"not found", "text/plain")

    def do_POST(self):
        # Only the page itself may press its buttons, not another website open in the same browser
        origin = self.headers.get("Origin") or self.headers.get("Referer") or ""
        if urlsplit(origin).netloc != self.headers.get("Host"):
            return self.send(403, b"refused", "text/plain")
        size = min(int(self.headers.get("Content-Length") or 0), 2000)
        form = parse_qs(self.rfile.read(size).decode("utf-8", "ignore"))
        cid = (form.get("id") or [""])[0]
        cid = int(cid) if cid.isdigit() else 0
        c, msg, act = open_db(CFG), "", urlsplit(self.path).path.strip("/")
        try:
            if act == "undo":
                updates.undo(c, cid)
            elif act in ("keep", "remove"):
                updates.answer(c, cid, act == "keep")
            elif act == "pause":
                updates.set_setting(c, "mode", "paused")
            elif act == "live":
                msg = updates.go_live(CFG, c) or "Automatic updates are on. The site is updated at the next round, within 10 minutes."
            else:
                return self.send(404, b"not found", "text/plain")
        finally:
            c.close()
        self.send_response(303)
        self.send_header("Location", "/" + ("?" + urlencode({"msg": msg}) if msg else ""))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(CFG["web"].get("port", 8080))
    print(f"FreeFanRadio Pi checker page on http://0.0.0.0:{port}/")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
