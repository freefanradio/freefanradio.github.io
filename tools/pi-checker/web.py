#!/usr/bin/env python3
"""Status page for the FreeFanRadio Pi checker: http://<pi-address>:8080/

Shows the last round, your site's stations and the candidate streams, each with
its last transcript and a 30-second clip you can play to judge it yourself.
Read-only: it only reads data/checks.db and data/clips/.
"""
import html
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from checker import load_config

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
        site_html = "".join(row_html(c, r) for r in site) or '<p class="m">No site station checked yet.</p>'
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
.chip.on{{background:#F5F5F2;color:#111214}} ul.live{{margin:4px 0;padding-left:18px}}
</style></head><body><main>
<h1>FreeFanRadio Pi checker</h1><p class="m">{run} The page refreshes every 2 minutes.</p>
<ul class="live">{live_html}</ul>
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

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(CFG["web"].get("port", 8080))
    print(f"FreeFanRadio Pi checker page on http://0.0.0.0:{port}/")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
