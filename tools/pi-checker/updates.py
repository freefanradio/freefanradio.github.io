#!/usr/bin/env python3
"""Turns the checker's results into station changes for freefanradio.ca.

  decide()   looks at what was heard and records changes (add, blocked, back, down, up, heard),
             or a question for Oliver when the Pi can't be sure.
  publish()  writes the published changes to pi_updates.json on the `pi-data` branch and asks GitHub
             to rebuild the site. The Pi never edits the site's own files.

Modes (kept in the database, switched from the status page):
  trial   changes are recorded and announced, nothing is published
  live    changes are published, at most `max_changes_per_day` a day
  paused  nothing is decided or published; the checks go on
"""
import base64
import hashlib
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

TZ = ZoneInfo("America/Toronto")
UA = "Mozilla/5.0 (X11; Linux aarch64) FreeFanRadio-PiChecker/2.0"
CANADA = re.compile(r", (ON|QC|BC|AB|SK|MB|NB|NS|PE|NL|YT|NT|NU)$")
ACTIVE = ("trial", "queued", "published")
STATION_TYPES = ("down", "up")          # about a station; all the others are about a station and a team
STATES = {s.lower() for s in """Alabama,Alaska,Arizona,Arkansas,California,Colorado,Connecticut,Delaware,Florida,Georgia,
Hawaii,Idaho,Illinois,Indiana,Iowa,Kansas,Kentucky,Louisiana,Maine,Maryland,Massachusetts,Michigan,Minnesota,Mississippi,
Missouri,Montana,Nebraska,Nevada,New Hampshire,New Jersey,New Mexico,New York,North Carolina,North Dakota,Ohio,Oklahoma,
Oregon,Pennsylvania,Rhode Island,South Carolina,South Dakota,Tennessee,Texas,Utah,Vermont,Virginia,Washington,
West Virginia,Wisconsin,Wyoming""".replace("\n", "").split(",")}


# ---------------------------------------------------------------- database
def migrate(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS changes(
        id INTEGER PRIMARY KEY, ts TEXT, day TEXT, type TEXT, league TEXT, slug TEXT, team TEXT,
        station_id TEXT, station TEXT, data TEXT, reason TEXT, status TEXT, approved INTEGER DEFAULT 0,
        published_day TEXT);
    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
    """)
    cols = {r[1] for r in db.execute("PRAGMA table_info(checks)")}
    new = {"station_id": "TEXT", "slug": "TEXT", "own": "INTEGER", "opp": "INTEGER", "game_label": "TEXT",
           "role": "TEXT", "direct": "TEXT"}
    if any(c not in cols for c in new):
        for c, t in new.items():
            if c not in cols:
                db.execute(f"ALTER TABLE checks ADD COLUMN {c} {t}")
        # Stations already heard have to be confirmed by the new rules: let them be tried again
        db.execute("UPDATE stations SET tries=0 WHERE kind='candidate' AND best IN ('GAME','MAYBE')")
    db.commit()


def setting(db, key, default=None):
    r = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_setting(db, key, value):
    db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    db.commit()


def mode(db):
    m = setting(db, "mode", "trial")
    return m if m in ("trial", "live", "paused") else "trial"


def now():
    return datetime.now(timezone.utc)


def today():
    return now().astimezone(TZ).strftime("%Y-%m-%d")


def local_day(ts):
    return datetime.fromisoformat(ts).astimezone(TZ).strftime("%Y-%m-%d")


def game_day(ts):
    """The evening a check belongs to: a game that ends after midnight counts for the day before."""
    return (datetime.fromisoformat(ts).astimezone(TZ) - timedelta(hours=5)).strftime("%Y-%m-%d")


def age_days(ts):
    return (now() - datetime.fromisoformat(ts)).total_seconds() / 86400


# ---------------------------------------------------------------- which team is meant
def norm(s):
    return re.sub(r"[^a-z0-9&]+", " ", re.sub(r"\(fl\)", "", (s or "").lower())).strip()


def resolve_team(teams, league, identity):
    """The site's team for a name used by free-sportsradio.com ("Iowa", "Blue Jackets"). None unless exactly one fits."""
    want, hits = norm(identity), []
    if not want:
        return None
    for t in teams:
        if t.get("league") != league:
            continue
        name = norm(re.sub(r" (Basketball|Football)$", "", t["name"]))
        names = {name, *(norm(a) for a in t.get("aka") or [])}
        if want in names or (league not in ("NCAAF", "NCAAB") and name.endswith(" " + want)):
            hits.append(t)
    return hits[0] if len(hits) == 1 else None


def freq_of(name):
    m = re.search(r"\b(\d{2,3}\.\d|\d{3,4})\b", name or "")
    return m.group(1) if m else None


def match_station(stations, name, url, call_sign, strip_url):
    """The site station that is the same as a free-sportsradio.com one, or None."""
    f, c, u = freq_of(name), call_sign(name), strip_url(url)
    for s in stations:
        if strip_url(s.get("stream")) == u or norm(s.get("name")) == norm(name):
            return s
        if c and f and call_sign(s.get("name")) == c and freq_of(s.get("frequency") or s.get("name")) == f:
            return s
    return None


# ---------------------------------------------------------------- an address the site's player can use
def direct_candidates(url):
    """https addresses to try, best first. The player can't use http, .m3u8 or playlists."""
    out = []
    if "/api/streams/" in url:                       # free-sportsradio.com's own relay of an http stream
        return out
    u = re.sub(r"^http://", "https://", url)
    m = re.search(r"\.live\.streamtheworld\.com(?::\d+)?/([A-Z0-9_]+?)(?:_SC)?(?:\?|$)", u)
    if m:
        mount = m.group(1)
        base = "https://playerservices.streamtheworld.com/api/livestream-redirect/"
        out += [base + mount + (".aac" if mount.endswith("AAC") else ".mp3")]
    m = re.search(r"live\.amperwave\.net/(?:manifest|playlist|direct)/([\w-]+?)-(?:hlsc\d?|ibc\d?|imc\d?)\b", u)
    if m:
        named = re.search(r"/(?:direct|playlist)/([\w-]+?)(?:\.(?:m3u|pls))?(?:\?|$)", u)
        if named:
            out.append(f"https://live.amperwave.net/direct/{named.group(1)}")
        out += [f"https://live.amperwave.net/direct/{m.group(1)}-{k}{n}" for n in range(1, 5) for k in ("ibc", "imc")]
    m = re.search(r"stream\.revma\.ihrhls\.com/(zc\d+)", u)
    if m:
        out.append(f"https://stream.revma.ihrhls.com/{m.group(1)}")
    if not out and not re.search(r"\.(m3u8?|pls)(\?|$)", u, re.I):
        out.append(u)
    return list(dict.fromkeys(out))


def plays(url):
    try:
        with requests.get(url, headers={"User-Agent": UA}, stream=True, timeout=(6, 8)) as r:
            ct = (r.headers.get("content-type") or "").lower()
            if r.status_code != 200 or not r.url.startswith("https://") or "mpegurl" in ct or "scpls" in ct \
                    or not (ct.startswith("audio/") or "ogg" in ct):
                return False
            got = 0
            for chunk in r.iter_content(4096):
                got += len(chunk)
                if got >= 8192:
                    return True
    except requests.RequestException:
        pass
    return False


def direct_url(url, known=None):
    """`known` = the address found last time, tried first: two checks have to be about the same address."""
    return next((u for u in dict.fromkeys([known, *direct_candidates(url)]) if u and plays(u)), None)


# ---------------------------------------------------------------- station details (FCC database)
def titled(city):
    c = " ".join(w.capitalize() for w in city.split())
    return re.sub(r"\bMc([a-z])", lambda m: "Mc" + m.group(1).upper(), c)


def fcc(call, freq, band):
    """(frequency, "City, ST") from the FCC, or None."""
    try:
        r = requests.get("https://publicfiles.fcc.gov/api/service/facility/search/" + call,
                         headers={"User-Agent": UA, "Accept": "application/xml"}, timeout=15)
        text = r.text if r.ok else ""
    except requests.RequestException:
        return None
    rows, cur = [], {}
    for k, v in re.findall(r"[<\"](callSign|communityCity|communityState|frequency)\"?\s*[>:]\s*\"?([^<\",}]+)", text):
        if k in cur:
            rows.append(cur)
            cur = {}
        cur[k] = v.strip()
    rows.append(cur)
    rows = [x for x in rows if len(x) == 4 and x["callSign"].split("-")[0].upper() == call]

    def num(x):
        try:
            return float(x)
        except ValueError:
            return 0.0
    exact = [x for x in rows if abs(num(x["frequency"]) - num(freq)) < 0.05]
    same_band = [x for x in rows if (num(x["frequency"]) < 200) == (band == "FM")]
    x = exact[0] if exact else (same_band[0] if len(same_band) == 1 else None)
    if not x or not re.fullmatch(r"[A-Z]{2}", x["communityState"]):
        return None
    f = num(x["frequency"])
    return (f"{f:.1f}" if f < 200 else str(int(f))), f"{titled(x['communityCity'])}, {x['communityState']}"


def new_station(name, desc, stream, lookup=fcc):
    """The record for a station the site doesn't have. None when its call letters or frequency are unknown."""
    m = re.search(r"\b([KW][A-Z]{2,3})\b.*?\b(\d{2,3}\.\d|\d{3,4})\s*(AM|FM)\b", name or "")
    if not m or not stream:
        return None
    call, freq, band = m.groups()
    found = lookup(call, freq, band)
    if found:
        freq, place = found
        title = f"{call} {freq} {place.rsplit(',', 1)[0]}"
    else:
        place = desc.strip() if (desc or "").strip().lower() in STATES else ""
        title = f"{call} {freq}"
    return {"id": call.lower() + freq.replace(".", ""), "title": title, "frequency": f"{freq} {band}",
            "location": place, "stream": stream}


# ---------------------------------------------------------------- decisions
def last_change(db, slug, sid, station_level=False):
    q = ("SELECT * FROM changes WHERE station_id=? AND type IN ('down','up') ORDER BY id DESC LIMIT 1", (sid,)) \
        if station_level else \
        ("SELECT * FROM changes WHERE station_id=? AND slug=? AND type NOT IN ('down','up') ORDER BY id DESC LIMIT 1",
         (sid, slug))
    return db.execute(*q).fetchone()


def already(db, type_, slug, sid):
    """True when this change was already made, is waiting, or was refused by Oliver."""
    c = last_change(db, slug, sid, type_ in STATION_TYPES)
    if not c:
        return False
    same = c["type"] == type_ or (type_ == "heard" and c["type"] in ("add", "back"))
    if c["status"] == "undone":
        return same and age_days(c["ts"]) < 90
    if c["status"] == "kept":
        return type_ == "ask" and age_days(c["ts"]) < 60
    if not same:
        return False
    # Published but the site still says otherwise after 2 days: Oliver changed it by hand, so judge again
    return c["status"] != "published" or age_days(c["ts"]) < 2


def confirmed(rows, min_gap=480):
    """Two checks at least 8 minutes apart that heard the play-by-play of this game, the team and its opponent both
    named over the two, and nothing blocked since. `rows` = this station's checks for this team, oldest first."""
    good = [r for r in rows if r["verdict"] == "GAME" and (r["own"] or r["opp"])]
    if len(good) < 2 or not any(r["own"] for r in good) or not any(r["opp"] for r in good):
        return False
    t = [datetime.fromisoformat(r["ts"]).timestamp() for r in good]
    return t[-1] - t[0] >= min_gap and rows[-1]["verdict"] != "BLOCKED"


def pending(rows):
    """Something was heard or refused once and needs a second check soon."""
    if not rows:
        return False
    last = rows[-1]
    recent = age_days(last["ts"]) < 0.25
    return recent and ((last["verdict"] == "GAME" and not confirmed(rows)) or
                       (last["verdict"] == "BLOCKED" and not blocked_twice(rows)))


def blocked_twice(rows):
    if not rows:
        return False
    same = [r for r in rows if r["game_label"] == rows[-1]["game_label"] and local_day(r["ts"]) == local_day(rows[-1]["ts"])]
    run = []
    for r in reversed(same):
        if r["verdict"] != "BLOCKED":
            break
        run.append(datetime.fromisoformat(r["ts"]).timestamp())
    return len(run) >= 2 and run[0] - run[-1] >= 1200 and not any(r["verdict"] == "GAME" for r in same)


def add_change(db, type_, job, station, reason, data=None, status=None):
    m = mode(db)
    status = status or ("queued" if m == "live" else "trial")
    slug = "" if type_ in STATION_TYPES else job["slug"]
    db.execute("INSERT INTO changes(ts,day,type,league,slug,team,station_id,station,data,reason,status) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (now().isoformat(timespec="seconds"), today(), type_, job["league"], slug, job["team"], station["id"],
                station.get("title") or station.get("name"), json.dumps(data) if data else None, reason, status))
    db.commit()
    return db.execute("SELECT * FROM changes ORDER BY id DESC LIMIT 1").fetchone()


def rows_for(db, key, since=None):
    return db.execute("SELECT * FROM checks WHERE key=? AND role IS NOT NULL AND ts>=? ORDER BY id",
                      (key, since or (now() - timedelta(days=30)).isoformat())).fetchall()


def decide(cfg, db, jobs, log, lookup=fcc):
    """`jobs` = the streams checked in this round, with job['verdict']. Returns the new changes."""
    if mode(db) == "paused":
        return []
    a = cfg["auto"]
    # Second checks are left out: they are mostly stations that failed the first time
    site = [j for j in jobs if j["kind"] == "site" and j["role"] == "offered" and j.get("order") != 0]
    bad = [j for j in site if j["verdict"] in ("BLOCKED", "DOWN")]
    if len(site) >= 5 and len(bad) / len(site) >= 0.6:
        log(f"{len(bad)} of {len(site)} site stations failed at once: probably the Pi's connection, nothing decided")
        db.executemany("UPDATE checks SET role=NULL WHERE id=?", [(j["check_id"],) for j in jobs if j.get("check_id")])
        db.commit()
        return []
    out = []
    for j in jobs:
        if not j.get("slug"):
            continue
        rows = rows_for(db, j["key"])
        if j["kind"] == "candidate":
            good = [r for r in rows if r["verdict"] == "GAME" and r["direct"] and r["direct"] == j.get("direct")]
            if not good or good[-1]["id"] != rows[-1]["id"] or not confirmed([*good]):
                continue
            st = j.get("site_station")
            rec = None if st else new_station(j["station"], j.get("desc"), j["direct"], lookup)
            if not st and not rec:
                log(f"{j['station']}: heard twice, but its call letters or frequency are unknown")
                continue
            target = st or rec
            if already(db, "add", j["slug"], target["id"]):
                continue
            out.append(add_change(db, "add", j, target, f"game heard twice, {j['game_label']}", rec))
            continue

        s = {"id": j["station_id"], "name": j["station"]}
        if j["role"] == "blocked":
            last = last_change(db, j["slug"], s["id"])
            rows = [r for r in rows if r["role"] == "blocked"]
            if last and last["type"] in ("blocked", "off"):
                rows = [r for r in rows if r["ts"] > last["ts"]]
            if confirmed(rows) and not already(db, "back", j["slug"], s["id"]):
                out.append(add_change(db, "back", j, s, f"game heard twice, {j['game_label']}"))
            continue
        if j["role"] == "down":
            if j["verdict"] not in ("DOWN", "BLOCKED") and not already(db, "up", "", s["id"]):
                out.append(add_change(db, "up", j, s, "its stream answers again"))
            continue

        # Offered on the site now
        if j["protected"]:
            pass                                    # Canadian stations: only the phone alert, never a change
        elif blocked_twice(rows):
            if not already(db, "blocked", j["slug"], s["id"]):
                out.append(add_change(db, "blocked", j, s, f"refused twice during {j['game_label']}"))
            continue
        elif j["verdict"] == "DOWN":
            days = []
            for r in db.execute("SELECT ts, verdict FROM checks WHERE station_id=? AND ts>=? AND role IS NOT NULL ORDER BY id DESC",
                                (s["id"], (now() - timedelta(days=30)).isoformat())):
                if r["verdict"] != "DOWN":
                    break
                days.append(local_day(r["ts"]))
            if len(set(days)) >= a["down_days"] and not already(db, "down", "", s["id"]):
                out.append(add_change(db, "down", j, s, f"no answer on {len(set(days))} different days"))
            continue
        last = last_change(db, j["slug"], s["id"])
        if last and last["type"] == "blocked" and last["status"] in ACTIVE and not j["protected"]:
            # Refused, then heard, before the site was even updated
            if confirmed([r for r in rows if r["ts"] > last["ts"]]):
                out.append(add_change(db, "back", j, s, f"game heard twice, {j['game_label']}"))
        elif confirmed(rows):
            if j.get("heard") is False and not already(db, "heard", j["slug"], s["id"]):
                out.append(add_change(db, "heard", j, s, f"game heard twice, {j['game_label']}"))
        elif j.get("heard") is False and not j["protected"] and not any(r["verdict"] == "GAME" for r in rows):
            games = {(r["game_label"], local_day(r["ts"])) for r in rows if r["verdict"] in ("OTHER", "SILENT", "MAYBE")}
            if len(games) >= a["ask_after_games"] and not already(db, "ask", j["slug"], s["id"]):
                out.append(add_change(db, "ask", j, s, f"{len(games)} games checked, never heard", status="asked"))
    return out


def describe(c):
    """One line for the phone and the status page."""
    team, st = c["team"], c["station"]
    text = {"add": f"Add {st} to {team}", "blocked": f"Stop offering {st} for {team}: blocked in Canada",
            "back": f"Offer {st} again for {team}", "heard": f"Validate {st} for {team}",
            "down": f"Hide {st}: its stream doesn't answer", "up": f"Show {st} again: its stream is back",
            "off": f"Stop offering {st} for {team}: never heard with a game",
            "ask": f"Keep {st} for {team}?"}[c["type"]]
    return f"{text} ({c['reason']})"


# ---------------------------------------------------------------- answers from the status page
def undo(db, change_id):
    db.execute("UPDATE changes SET status='undone' WHERE id=? AND status IN ('trial','queued','published')", (change_id,))
    db.commit()


def answer(db, change_id, keep):
    c = db.execute("SELECT * FROM changes WHERE id=? AND status='asked'", (change_id,)).fetchone()
    if not c:
        return
    db.execute("UPDATE changes SET status='kept' WHERE id=?", (change_id,))
    if not keep:
        db.execute("INSERT INTO changes(ts,day,type,league,slug,team,station_id,station,reason,status,approved) "
                   "VALUES(?,?,'off',?,?,?,?,?,?,?,1)",
                   (now().isoformat(timespec="seconds"), today(), c["league"], c["slug"], c["team"], c["station_id"],
                    c["station"], "your answer", "queued" if mode(db) == "live" else "trial"))
    db.commit()


def go_live(cfg, db):
    """Trial changes that weren't undone count as approved and are published together."""
    if not token(cfg):
        return "First connect the Pi to GitHub: .venv/bin/python checker.py setup-github"
    set_setting(db, "mode", "live")
    db.execute("UPDATE changes SET status='queued', approved=1 WHERE status='trial'")
    db.commit()
    return ""


# ---------------------------------------------------------------- the file the site reads
def overlay(db):
    links, adds, down = {}, {}, {}
    for c in db.execute("SELECT * FROM changes WHERE status='published' ORDER BY id"):
        sid, slug, day, t = c["station_id"], c["slug"], c["day"], c["type"]
        if t == "down":
            down[sid] = day
        elif t == "up":
            down.pop(sid, None)
        else:
            if t == "add" and c["data"]:
                adds[sid] = json.loads(c["data"])
            links.setdefault(slug, {})[sid] = {{"blocked": "blocked", "off": "off"}.get(t, "heard"): day}
    used = {sid for team in links.values() for sid in team}
    return {"version": 1, "stations": [adds[k] for k in sorted(adds) if k in used],
            "links": {k: dict(sorted(v.items())) for k, v in sorted(links.items())}, "down": dict(sorted(down.items()))}


def promote(cfg, db):
    """Queued changes become published, within the daily limit. Validations and approved changes don't count."""
    d = today()
    used = db.execute("SELECT COUNT(*) FROM changes WHERE published_day=? AND approved=0 AND type!='heard' "
                      "AND status='published'", (d,)).fetchone()[0]
    for c in db.execute("SELECT * FROM changes WHERE status='queued' ORDER BY id").fetchall():
        free = c["approved"] or c["type"] == "heard"
        if not free and used >= cfg["auto"]["max_changes_per_day"]:
            continue
        used += 0 if free else 1
        db.execute("UPDATE changes SET status='published', published_day=? WHERE id=?", (d, c["id"]))
    db.commit()


# ---------------------------------------------------------------- GitHub
def token_path(cfg):
    return os.path.join(cfg["data_dir"], "github_token")


def token(cfg):
    try:
        return open(token_path(cfg), encoding="utf-8").read().strip()
    except OSError:
        return ""


class GitHub:
    def __init__(self, cfg, tok=None):
        g = cfg["github"]
        self.base, self.branch, self.file = f"{g['api']}/repos/{g['repo']}", g["branch"], g["file"]
        self.h = {"Authorization": f"Bearer {tok or token(cfg)}", "Accept": "application/vnd.github+json",
                  "X-GitHub-Api-Version": "2022-11-28", "User-Agent": UA}

    def call(self, method, path, ok=(200, 201, 204), **kw):
        r = requests.request(method, self.base + path, headers=self.h, timeout=30, **kw)
        if r.status_code not in ok:
            try:
                msg = r.json().get("message", "")
            except ValueError:
                msg = ""
            raise RuntimeError(f"GitHub {method} {path.split('?')[0] or '/'}: HTTP {r.status_code} {msg}"[:200])
        return r

    def ensure_branch(self):
        if self.call("GET", f"/git/ref/heads/{self.branch}", ok=(200, 404)).status_code == 200:
            return
        main = self.call("GET", "/git/ref/heads/main").json()["object"]["sha"]
        self.call("POST", "/git/refs", json={"ref": f"refs/heads/{self.branch}", "sha": main})

    def write(self, text, message):
        old = self.call("GET", f"/contents/{self.file}?ref={self.branch}", ok=(200, 404))
        body = {"message": message, "branch": self.branch, "content": base64.b64encode(text.encode()).decode()}
        if old.status_code == 200:
            body["sha"] = old.json()["sha"]
        self.call("PUT", f"/contents/{self.file}", json=body)

    def rebuild(self):
        self.call("POST", "/dispatches", json={"event_type": "pi-update"})


def publish(cfg, db, log):
    """Sends the file when it changed. Safe to call every round: a failure is simply retried."""
    if mode(db) != "live":
        return None
    promote(cfg, db)
    data = overlay(db)
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    digest = hashlib.sha256(text.encode()).hexdigest()
    if digest == setting(db, "published_digest", ""):
        return None
    if time.time() - float(setting(db, "published_at", 0)) < 60 * cfg["auto"]["publish_every_minutes"]:
        return None
    try:
        gh = GitHub(cfg)
        gh.ensure_branch()
        gh.write(text, f"Pi station updates {today()}")
        gh.rebuild()
    except (RuntimeError, requests.RequestException) as e:
        n = int(setting(db, "publish_failures", 0)) + 1
        set_setting(db, "publish_failures", n)
        log(f"publishing failed ({n}): {e}")
        return f"Can't publish to GitHub: {e}" if n == 3 else None
    set_setting(db, "published_digest", digest)
    set_setting(db, "published_at", time.time())
    set_setting(db, "publish_failures", 0)
    log("published station updates; the site is rebuilding")
    return None


def setup_github(cfg, db, tok):
    """Checks a new access key and saves it on the Pi only."""
    if not re.fullmatch(r"[A-Za-z0-9_]{20,300}", tok or ""):
        return "That doesn't look like a GitHub access key."
    try:
        gh = GitHub(cfg, tok)
        gh.ensure_branch()
        gh.write(json.dumps(overlay(db), indent=1, ensure_ascii=False) + "\n", "Connect the Pi")
    except (RuntimeError, requests.RequestException) as e:
        return f"{e}\nCheck that the key is for this repository only, with Contents: Read and write."
    fd = os.open(token_path(cfg), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(tok)
    os.chmod(token_path(cfg), 0o600)
    return ""


# ---------------------------------------------------------------- weekly summary: silence means the Pi has stopped
def weekly(db):
    n = now().astimezone(TZ)
    week = n.strftime("%G-W%V")
    if n.weekday() != 0 or n.hour < 9 or setting(db, "weekly") == week:
        return None
    first = setting(db, "weekly") is None
    set_setting(db, "weekly", week)
    since = (now() - timedelta(days=7)).isoformat()
    checks = db.execute("SELECT COUNT(*) FROM checks WHERE ts>=?", (since,)).fetchone()[0]
    if first and not checks:
        return None
    by = dict(db.execute("SELECT type, COUNT(*) FROM changes WHERE ts>=? AND status IN ('trial','queued','published') "
                         "GROUP BY type", (since,)).fetchall())
    asks = db.execute("SELECT COUNT(*) FROM changes WHERE status='asked'").fetchone()[0]
    lines = [f"{checks} checks this week. Mode: {mode(db)}.",
             f"Added {by.get('add', 0)}, blocked {by.get('blocked', 0)}, back {by.get('back', 0)}, "
             f"hidden {by.get('down', 0)}, validated {by.get('heard', 0)}."]
    if asks:
        lines.append(f"{asks} question(s) waiting for you on the status page.")
    return lines
