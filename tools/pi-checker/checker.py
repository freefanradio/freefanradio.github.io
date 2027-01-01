#!/usr/bin/env python3
"""FreeFanRadio Pi checker.

During live games it records a short clip from each station, transcribes it on
the Pi (faster-whisper) and decides whether the station carries the game from
Canada. Three kinds of stations are checked:

  site       stations already on freefanradio.ca, for teams playing right now
             (is the stream still carrying the game, or blocked, or down?)
  candidate  streams listed on free-sportsradio.com for live games that are not
             on freefanradio.ca yet (do they carry the game from Canada?)
  watch      stations that may carry a national game, whoever plays (TSN and the NFL):
             which game is it? Only reported, never a change on the site

Verdicts: GAME (play-by-play heard and a team named), MAYBE (sounds like the
sport, no team named: listen to the clip), BLOCKED (geo-block message, or HTTP
403/451), OTHER (other programming), SILENT, DOWN (no audio / server error).

What to do with the results (add a station, stop offering a blocked one...) is decided in updates.py.

Usage:
  checker.py run                 one round (systemd timer runs this every 10 min)
  checker.py test URL [--league NHL] [--teams "Bruins,Rangers"]
  checker.py status              print the station table
  checker.py warmup              download the speech model
  checker.py notify-test         send a test phone notification
  checker.py setup-github        connect the Pi to GitHub (asks for the access key, saves it on the Pi)
"""
import argparse
import csv
import difflib
import fcntl
import getpass
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

import requests
import yaml

import updates

HERE = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (X11; Linux aarch64) FreeFanRadio-PiChecker/1.0"

DEFAULTS = {
    "data_dir": "data",
    "site_api": "https://freefanradio.ca/api/stations.json",
    "fsr_base": "https://www.free-sportsradio.com",
    # free-sportsradio.com score pages to scan for candidate streams
    "fsr_leagues": ["nhl", "nfl", "ncaaf", "ncaab", "nba", "mlb", "mls"],
    "check_site_stations": True,
    "check_candidates": True,
    "whisper_model": "base.en",      # tiny.en is ~3x faster on a Pi 4, less accurate
    "whisper_model_fr": "base",      # multilingual model, loaded only for French stations
    "whisper_threads": 4,
    "clip_seconds": 40,              # recorded per station
    "skip_seconds": 10,              # dropped from the start (ads played to new listeners)
    "run_budget_seconds": 540,       # stop starting new checks after this (timer is 10 min)
    "capture_workers": 3,
    "max_tries": 4,                  # per candidate, then it rests ...
    "retry_after_days": 30,          # ... for this long
    "site_recheck_minutes": 45,      # a validated site station is checked at most this often per game
    "retry_minutes": 15,             # sooner when the last check was unclear (often an ad)
    # Stations that may carry any game of a league (national broadcasts): listened to and reported only
    "watch": [{"league": "NFL", "stations": ["tsn690", "tsn1200", "tsn1050"]}],
    "watch_minutes": 20,
    "candidate_unknown_teams": False,  # also test streams for teams that aren't on the site
    "auto": {"max_changes_per_day": 5, "down_days": 3, "ask_after_games": 5, "enough_stations": 4,
             "publish_every_minutes": 20},
    "github": {"api": "https://api.github.com", "repo": "freefanradio/freefanradio.github.io",
               "branch": "pi-data", "file": "pi_updates.json"},
    "keep_clips": True,
    "ntfy": {"server": "https://ntfy.sh", "topic": "", "click_url": ""},
    "web": {"port": 8080},
    "git": {"enabled": False, "repo_dir": "", "branch": "pi-checks", "push_every_minutes": 60},
}

ESPN = "https://site.api.espn.com/apis/site/v2/sports/"
ESPN_PATH = {"NHL": "hockey/nhl", "NFL": "football/nfl", "NBA": "basketball/nba", "MLB": "baseball/mlb",
             "MLS": "soccer/usa.1", "NCAAF": "football/college-football",
             "NCAAB": "basketball/mens-college-basketball"}
ESPN_QUERY = {"NCAAF": "?groups=80&limit=300", "NCAAB": "?groups=50&limit=400"}
BREAK = re.compile(r"^(end|int|half)|intermission|halftime|end of|delayed|postponed", re.I)

RANK = {"GAME": 6, "MAYBE": 5, "BLOCKED": 4, "OTHER": 3, "SILENT": 2, "DOWN": 1, None: 0, "": 0}


# ---------------------------------------------------------------- config / db
def load_config(path=None):
    path = path or os.path.join(HERE, "config.yml")
    cfg = json.loads(json.dumps(DEFAULTS))
    if os.path.exists(path):
        user = yaml.safe_load(open(path, encoding="utf-8")) or {}
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    if not os.path.isabs(cfg["data_dir"]):
        cfg["data_dir"] = os.path.join(HERE, cfg["data_dir"])
    os.makedirs(os.path.join(cfg["data_dir"], "clips"), exist_ok=True)
    os.makedirs(os.path.join(cfg["data_dir"], "reports"), exist_ok=True)
    return cfg


def open_db(cfg):
    db = sqlite3.connect(os.path.join(cfg["data_dir"], "checks.db"), timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS stations(
        key TEXT PRIMARY KEY, kind TEXT, league TEXT, team TEXT, station TEXT, url TEXT,
        verdict TEXT, best TEXT, tries INTEGER DEFAULT 0, last_ts TEXT, last_game TEXT,
        last_text TEXT, evidence TEXT, evidence_game TEXT, clip TEXT, streak INTEGER DEFAULT 0,
        alerted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS checks(
        id INTEGER PRIMARY KEY, ts TEXT, key TEXT, kind TEXT, league TEXT, team TEXT, station TEXT,
        game TEXT, verdict TEXT, detail TEXT, text TEXT, secs REAL);
    CREATE TABLE IF NOT EXISTS runs(
        id INTEGER PRIMARY KEY, ts TEXT, live TEXT, jobs INTEGER, checked INTEGER, secs REAL, note TEXT);
    CREATE INDEX IF NOT EXISTS checks_key ON checks(key, ts);
    """)
    updates.migrate(db)
    return db


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_iso(s):
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def get_json(url, timeout=15):
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
        return r.json() if r.ok else None
    except (requests.RequestException, ValueError):
        return None


CALL_SIGN = re.compile(r"\b([CKW][A-Z]{2,3})(?:-FM|-AM)?\b")


def call_sign(name):
    """KFAN from 'KFAN 100.3 Minneapolis' or 'KFAN 100.3 FM'; None for 'Virginia Tech Radio'."""
    m = CALL_SIGN.search(name or "")
    return m.group(1) if m else None


def strip_url(u):
    p = urlsplit(u or "")
    return (p.netloc + p.path).rstrip("/").lower()


# ---------------------------------------------------------------- live games
def team_words(*names):
    """Words that identify a team in commentary: nickname, city, aka."""
    words = set()
    for n in names:
        for part in re.split(r"[,/]| at | vs\.? ", n or "", flags=re.I):
            part = part.strip()
            if len(part) >= 3:
                words.add(part.lower())
                last = part.split()[-1]
                if len(last) >= 4 and last.lower() not in GENERIC:
                    words.add(last.lower())
    return sorted(words)


# Words that never identify a team alone, and words that make a different team of the one next to them:
# "Iowa State" isn't Iowa, "South Carolina" isn't Carolina
GENERIC = {"state", "tech", "university", "college", "city", "united", "basketball", "football", "hockey", "radio",
           "bay", "north", "south", "east", "west", "central", "the", "new", "saint", "green", "golden"}
AFTER = {"state", "tech", "a&m", "southern", "central", "international"}
BEFORE = {"north", "northern", "south", "southern", "east", "eastern", "west", "western", "central", "middle"}


def named_in(text, words):
    """The team words really used for that team in the text."""
    t, found = text.lower(), []
    for w in words:
        if w in GENERIC:
            continue
        for m in re.finditer(rf"(?<![\w&]){re.escape(w)}(?![\w&])", t):
            after = re.match(r"[\s,]*([\w&]+)", t[m.end():])
            before = re.search(r"([\w&]+)\s*$", t[:m.start()])
            a, b = after and after.group(1), before and before.group(1)
            if a in AFTER and f"{w} {a}" not in words:
                continue
            if b in BEFORE and f"{b} {w}" not in words:
                continue
            found.append(w)
            break
    return found


def two_sides(own, opp):
    """Words for the team and for its opponent, without the ones they share."""
    a, b = set(own), set(opp)
    return sorted(a - b), sorted(b - a)


def espn_live_games(league):
    j = get_json(ESPN + ESPN_PATH[league] + "/scoreboard" + ESPN_QUERY.get(league, ""))
    games = []
    for ev in (j or {}).get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        st = (comp.get("status") or ev.get("status") or {}).get("type") or {}
        if st.get("state") != "in":
            continue
        sides = []
        for c in comp.get("competitors", []):
            t = c.get("team") or {}
            sides.append({"abbr": t.get("abbreviation"), "id": str(t.get("id")), "home": c.get("homeAway") == "home",
                          "names": [t.get("displayName"), t.get("shortDisplayName"), t.get("location"), t.get("name")]})
        away = next((s for s in sides if not s["home"]), None)
        home = next((s for s in sides if s["home"]), None)
        if not away or not home:
            continue
        detail = st.get("shortDetail") or st.get("detail") or ""
        games.append({"league": league, "label": f"{away['names'][1]} at {home['names'][1]}", "status": detail,
                      "break": bool(BREAK.search(detail)), "sides": sides})
    return games


def side_of(t, g):
    """The side of an ESPN game that is this team of the site, or None."""
    return next((s for s in g["sides"] if (t.get("espn_id") and s["id"] == str(t["espn_id"]))
                 or (not t.get("espn_id") and t.get("abbr") and s["abbr"] == t["abbr"])), None)


def site_jobs(cfg, log):
    api = get_json(cfg["site_api"])
    if not api:
        log("site API unreachable")
        return [], None
    if not cfg["check_site_stations"]:
        return [], api
    stations = {s["id"]: s for s in api.get("stations", []) if s.get("stream")}
    teams = [t for t in api.get("teams", []) if t.get("league") in ESPN_PATH and (t.get("stations") or t.get("blocked"))]
    jobs, live = [], {}
    api["_live"] = live
    for league in sorted({t["league"] for t in teams}):
        live[league] = espn_live_games(league)
        for g in live[league]:
            for t in teams:
                if t["league"] != league:
                    continue
                side = side_of(t, g)
                if not side:
                    continue
                if g["break"]:
                    log(f"break: {g['label']} ({g['status']})")
                    break
                other = next(s for s in g["sides"] if s is not side)
                own, opp = two_sides(team_words(*side["names"], *(t.get("aka") or [])), team_words(*other["names"]))
                for sid in list(t.get("stations") or []) + list(t.get("blocked") or []):
                    s = stations.get(sid)
                    if not s:
                        continue
                    role = "down" if s.get("down") else "blocked" if sid in (t.get("blocked") or []) else "offered"
                    jobs.append({"kind": "site", "league": league, "team": t["name"], "station": s["name"],
                                 "station_id": sid, "slug": t["slug"], "role": role, "url": s["stream"],
                                 "protected": bool(updates.CANADA.search(s.get("location") or "")),
                                 "heard": sid in t["heard"] if "heard" in t else None,
                                 "game": f"{g['label']} {g['status']}", "game_label": g["label"],
                                 "own": own, "opp": opp, "ids": (side["id"], other["id"]), "lang": "fr" if sid in (t.get("fr") or []) else "en"})
    return jobs, api


def candidate_jobs(cfg, api, log):
    if not cfg["check_candidates"] or not api:
        return []
    base = cfg["fsr_base"].rstrip("/")
    stations = [s for s in api.get("stations", []) if s.get("stream")]
    jobs = []
    for l in cfg["fsr_leagues"]:
        j = get_json(f"{base}/api/scores/{l}?scorePage=2")
        if j is None:
            log(f"free-sportsradio {l}: no answer")
            continue
        for d in (j.get("scores") or {}).get("days") or []:
            for e in d.get("events") or []:
                if e.get("state") != "live":
                    continue
                label, status = e.get("label") or "", e.get("status") or ""
                if BREAK.search(status):
                    log(f"break: {label} ({status})")
                    continue
                sides = re.split(r" at | vs\.? ", label)
                for s in e.get("playableStations") or []:
                    ref, who = s.get("streamReference") or "", s.get("identity") or ""
                    if not ref:
                        continue
                    url = urljoin(base + "/", ref)
                    if "/api/streams/" in url:      # an http stream: the site's player can't use it
                        continue
                    team = updates.resolve_team(api.get("teams", []), l.upper(), who)
                    if not team and not cfg["candidate_unknown_teams"]:
                        continue
                    same = updates.match_station(stations, s.get("name"), url, call_sign, strip_url)
                    if team:
                        linked = list(team.get("stations") or []) + list(team.get("blocked") or [])
                        # The same station can have another name here ("CJCL 590 AM" is Sportsnet 590)
                        freq = updates.freq_of(s.get("name"))
                        here = [x for x in stations if x["id"] in linked]
                        if (same and same["id"] in linked) or \
                                (freq and any(updates.freq_of(x.get("frequency") or "") == freq for x in here)):
                            continue
                        if len([x for x in team.get("heard") or [] if x in (team.get("stations") or [])]) \
                                >= cfg["auto"]["enough_stations"]:
                            continue
                    other = next((x for x in sides if updates.norm(x) != updates.norm(who)), "")
                    own, opp = two_sides(team_words(who, *((team or {}).get("aka") or [])), team_words(other))
                    ids = next(((a["id"], b["id"]) for g in api.get("_live", {}).get(l.upper(), []) if team and side_of(team, g)
                                for a in [side_of(team, g)] for b in g["sides"] if b is not a), (None, None))
                    jobs.append({"kind": "candidate", "league": l.upper(), "team": team["name"] if team else who,
                                 "station": s.get("name") or "", "desc": s.get("description") or "", "url": url,
                                 "slug": team["slug"] if team else "", "station_id": same["id"] if same else "",
                                 "site_station": same, "role": "candidate", "protected": False,
                                 "game": f"{label} {status}".strip(), "game_label": label, "own": own, "opp": opp, "ids": ids,
                                 "lang": "en"})
    return jobs


def watch_jobs(cfg, api):
    """One job per station of the `watch` setting, to be compared with every game of the league in progress."""
    stations = {s["id"]: s for s in (api or {}).get("stations", []) if s.get("stream")}
    jobs = []
    for w in cfg.get("watch") or []:
        games = []
        for g in (api or {}).get("_live", {}).get(w["league"], []):
            if g["break"]:
                continue
            a, b = g["sides"][0], g["sides"][1]
            own, opp = two_sides(team_words(*a["names"]), team_words(*b["names"]))
            games.append({"label": g["label"], "game": f"{g['label']} {g['status']}", "own": own, "opp": opp,
                          "ids": (a["id"], b["id"])})
        for sid in w["stations"] if games else []:
            s = stations.get(sid)
            if s:
                label = games[0]["label"] if len(games) == 1 else f"{len(games)} {w['league']} games"
                jobs.append({"kind": "watch", "league": w["league"], "team": f"Any {w['league']} game", "station": s["name"],
                             "station_id": sid, "slug": "", "role": "watch", "url": s["stream"], "protected": True,
                             "games": games, "game": label, "game_label": label, "own": [], "opp": [], "lang": "en"})
    return jobs


def same_watch_game(rows):
    """This station's latest checks that heard the same game as the last one."""
    return [r for r in rows if r["game_label"] == rows[-1]["game_label"] and updates.age_days(r["ts"]) < 0.3] if rows else []


def classify_watch(job, res, text):
    """Which of the games in progress is it? The one whose teams and players are named the most."""
    found = []
    for g in job["games"]:
        verdict, detail = classify({**job, **g}, res, text)
        if verdict not in ("GAME", "MAYBE", "OTHER"):
            return verdict, detail
        found.append((RANK[verdict], res.get("named", 0), res.get("own", False), res.get("opp", False), verdict, detail, g))
    found.sort(key=lambda f: f[:2], reverse=True)
    best = found[0]
    _, n, res["own"], res["opp"], verdict, detail, g = best
    if verdict == "GAME":
        if len(found) > 1 and found[1][4] == "GAME" and found[1][1] >= n:
            return "MAYBE", detail + "; more than one game named"
        job["game"], job["game_label"] = g["game"], g["label"]
    return verdict, detail


def job_key(j):
    return "|".join([j["kind"], j["league"], j["team"], j["station"]])


def select_jobs(cfg, db, jobs):
    picked, seen_urls = [], {}
    now = datetime.now(timezone.utc)
    for j in jobs:
        j["key"] = job_key(j)
        row = db.execute("SELECT * FROM stations WHERE key=?", (j["key"],)).fetchone()
        j["tries"] = row["tries"] if row else 0
        if j["kind"] == "watch":
            rows = updates.rows_for(db, j["key"])
            age = updates.age_days(rows[-1]["ts"]) * 1440 if rows else 1e9
            heard = rows and rows[-1]["verdict"] == "GAME" and age < 360 and \
                any(g["label"] == rows[-1]["game_label"] for g in j["games"])
            sure = heard and updates.confirmed(same_watch_game(rows))
            if sure or age < (8 if heard else cfg["watch_minutes"]):
                continue                            # the answer for this game is known, or too soon
            j["also"], u = [], strip_url(j["url"])
            if u in seen_urls:
                seen_urls[u]["also"].append(j)
            else:
                seen_urls[u] = j
                j["order"] = 0 if heard else 2
                picked.append(j)
            continue
        last = parse_iso(row["last_ts"]) if row else None
        same_game = row and last and row["last_game"] == j["game_label"] and now - last < timedelta(hours=8)
        past = updates.rows_for(db, j["key"])
        waiting = updates.pending(past) and (j["kind"] == "site" or past[-1]["verdict"] == "GAME")
        if j["kind"] == "candidate":
            j["known"] = next((r["direct"] for r in reversed(past) if r["direct"]), None)
        if j["kind"] == "candidate" and row:
            done = updates.last_change(db, j["slug"], j["station_id"]) if j["station_id"] else \
                db.execute("SELECT * FROM changes WHERE slug=? AND type='add' AND json_extract(data,'$.stream') IS NOT NULL "
                           "AND station_id LIKE ? ORDER BY id DESC LIMIT 1",
                           (j["slug"], (call_sign(j["station"]) or "?").lower() + "%")).fetchone()
            if done and done["type"] == "add":
                continue
            # A stream that refused or didn't answer twice in a row isn't worth more time
            dead = len(past) >= 2 and all(r["verdict"] in ("BLOCKED", "DOWN") for r in past[-2:])
            if (row["tries"] >= cfg["max_tries"] or dead) and not waiting:
                if last and now - last < timedelta(days=cfg["retry_after_days"]):
                    continue
                db.execute("UPDATE stations SET tries=0 WHERE key=?", (j["key"],))
                j["tries"] = 0
        # How long to wait before listening to the same station again during the same game
        if same_game:
            # A refusal is checked again later: some stations refuse only around the start of the game
            wait = (25 if past[-1]["verdict"] == "BLOCKED" else 8) if waiting else cfg["site_recheck_minutes"]
            if not waiting and j["role"] == "offered" and j.get("heard") is not True and row["verdict"] != "GAME":
                wait = cfg["retry_minutes"]
            if now - last < timedelta(minutes=wait):
                continue
        u = strip_url(j["url"])
        j["also"] = []
        if u in seen_urls:                          # one station, two teams playing: record once, judge for both
            seen_urls[u]["also"].append(j)
            continue
        seen_urls[u] = j
        first = not same_game
        j["order"] = 0 if waiting else \
            1 if j["role"] == "offered" and first else \
            2 if j["role"] in ("blocked", "down") and first else \
            3 if j["kind"] == "candidate" else 4
        picked.append(j)
    picked.sort(key=lambda j: (j["order"], j["tries"]))
    return picked


# ---------------------------------------------------------------- audio
def resolve(url, depth=0):
    """Follow redirects and .pls/.m3u playlists. Returns (url, http_status, error)."""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, stream=True, timeout=(8, 12), allow_redirects=True)
    except requests.RequestException as e:
        return None, None, "connect: " + re.sub(r"\s+", " ", str(e))[:120]
    try:
        code, final, ct = r.status_code, r.url, (r.headers.get("content-type") or "").lower()
        if code >= 400:
            return None, code, f"HTTP {code}"
        if "text/html" in ct:
            return None, code, "web page instead of audio"
        if re.search(r"\.(pls|m3u8?)(\?|$)", final, re.I) or "mpegurl" in ct or "scpls" in ct:
            body = r.raw.read(65536, decode_content=True).decode("utf-8", "ignore")
            if "#EXT-X-" in body:
                return final, code, None                   # HLS: ffmpeg reads it directly
            m = re.search(r"(?:File\d+=)?(https?://\S+)", body)
            if not m or depth > 2:
                return None, code, "empty playlist"
            return resolve(m.group(1).strip(), depth + 1)
        return final, code, None
    finally:
        r.close()


def capture(cfg, job, workdir):
    """Record the clip to WAV (16 kHz mono). Adds url/http/err/wav/dur to a result dict."""
    res = {"t0": time.time()}
    if job["kind"] == "candidate":
        # Listen to the address the site's player would use, so that's the one we know works
        job["direct"] = updates.direct_url(job["url"], job.get("known"))
    url, code, err = resolve(job.get("direct") or job["url"])
    res["http"] = code
    if err:
        res["err"] = err
        return res
    wav = os.path.join(workdir, re.sub(r"\W+", "_", job["key"])[:80] + ".wav")
    secs = cfg["clip_seconds"]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-user_agent", UA,
           "-rw_timeout", "15000000", "-i", url, "-t", str(secs), "-vn", "-ac", "1", "-ar", "16000", "-y", wav]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=secs + 35)
        msg = (p.stderr or "").strip().splitlines()[-1:] or [""]
    except subprocess.TimeoutExpired:
        msg = ["ffmpeg timed out"]
    if not os.path.exists(wav) or os.path.getsize(wav) < 16000 * 2 * 4:
        res["err"] = "no audio" + (f" ({msg[0][:120]})" if msg[0] else "")
        if os.path.exists(wav):
            os.remove(wav)
        return res
    res["wav"] = wav
    res["dur"] = (os.path.getsize(wav) - 44) / 32000
    return res


def load_audio(cfg, wav, dur):
    import numpy as np
    with wave.open(wav, "rb") as w:
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    skip = cfg["skip_seconds"] if dur >= cfg["skip_seconds"] + 12 else 0
    a = a[int(skip * 16000):]
    return a[: 30 * 16000], skip


def save_clip(cfg, job, wav, skip):
    if not cfg["keep_clips"]:
        return None
    name = re.sub(r"\W+", "-", job["key"].lower()).strip("-")[:90] + ".ogg"
    out = os.path.join(cfg["data_dir"], "clips", name)
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", str(skip), "-i", wav, "-t", "30",
                    "-c:a", "libopus", "-b:a", "24k", "-y", out], capture_output=True, timeout=60)
    return name if os.path.exists(out) else None


class Transcriber:
    def __init__(self, cfg):
        self.cfg, self.models = cfg, {}

    def model(self, lang):
        name = self.cfg["whisper_model_fr"] if lang == "fr" else self.cfg["whisper_model"]
        if name not in self.models:
            from faster_whisper import WhisperModel
            self.models[name] = WhisperModel(name, device="cpu", compute_type="int8",
                                             cpu_threads=int(self.cfg["whisper_threads"]),
                                             download_root=os.path.join(self.cfg["data_dir"], "models"))
        return self.models[name]

    def __call__(self, audio, lang="en"):
        # A higher no-speech threshold keeps announcer speech over crowd noise and music beds
        segs, _ = self.model(lang).transcribe(audio, language=lang, beam_size=1, vad_filter=False,
                                              condition_on_previous_text=False, no_speech_threshold=0.85)
        return " ".join(s.text.strip() for s in segs).strip()


# ---------------------------------------------------------------- verdict
BLOCK = re.compile(
    r"outside (of )?(the )?(approved|united states|u\.?\s?s\.?|our (broadcast|listening|coverage) area)"
    r"|not (currently )?available (in|outside|to listeners|for listeners|for streaming|at this time)|not in an area"
    r"|outside (of )?(the )?geographic|geographic area that|mile radius of"
    r"|regular stream will resume|(nba|nfl|nhl|mlb) territory"
    r"|international (streaming|listeners)|do not offer international"
    r"|not authori[sz]ed|restricted in your|due to (league|broadcast|licensing|contractual) (rights|restrictions)"
    r"|blacked out|blackout|location services|no longer in use|is currently only available"
    r"|n'est pas disponible|hors du canada|restrictions? (de|g[ée]ographique)", re.I)

# (strong terms count 2, weak terms 1) per sport
SPORT_TERMS = {
    "hockey": (r"puck|face ?off|power ?play|penalty kill|blue ?line|slap ?shot|wrist ?shot|wrister|icing|offsides?"
               r"|goaltender|goalie|crease|defen[cs]em[ae]n|short[- ]?handed|empty net|one[- ]timer|neutral zone|top shelf"
               r"|(five|5)[- ]hole|butterfly|(first|second|third|1st|2nd|3rd) period|breakaway|odd[- ]man rush"
               r"|forecheck\w*|back ?hand\w*|penalty box|takeaway|hockey game|line change|between the pipes"
               r"|red line|goal line|behind the net|(left|right|far|near) wing|high[- ]sticking|tripping|hooking"
               r"|poke check|half wall|the slot|offensive zone|defensive zone|loose puck",
               r"shot|save|saved|period|zone|net|boards|rebound|glove|stick|skates?|circle|goal|goals|scored|pass"
               r"|corner|point|hockey|shift|bench|checked|on the ice|center|wing|whistle|minor|pads?|post|deflect\w*"
               r"|chips?|chipped|dumps?|dumped|clears?|slot|lead|to go|to play"),
    "football": (r"line of scrimmage|first down|second down|third down|fourth down|first and|second and|third and"
                 r"|fourth and|touchdown|field goal|end zone|quarterback|handoff|shotgun|snap|blitz|sack|interception"
                 r"|incomplete|punt|kickoff|running back|wide receiver|red zone|two[- ]minute warning|flag on the play"
                 r"|under center|play action|the pistol|hash(es)?|man coverage|passing down|defensive front",
                 r"yard|yards|pass|drive|tackle|pocket|huddle|rush|carry|coverage|sideline|receiver|timeout|offense|defense"
                 r"|throws?|threw|fumble|complete|quarter|secondary|linebacker|cornerback|to go"),
    "basketball": (r"layup|lay-up|jumper|jump shot|three[- ]pointer|three[- ]point|free throws?|shot clock|dribbl\w*"
                   r"|baseline|in the paint|dunk\w*|fast ?break|point guard|tip[- ]off|inbound\w*|from downtown|back ?court"
                   r"|front ?court|half ?court|full ?court|time ?line|lay up|corner three|for three|a three|three ball|threes"
                   r"|put ?back|pull[- ]up|top of the (key|circle)|foul line|charity stripe|double[- ]team|(in|into|of) the lane"
                   r"|(left|right|deep|far|near) wing|(left|right) elbow|at the rim|jab step|bounce pass|alley[- ]oop"
                   r"|high post|low post|second chance|off the (glass|rim)|step[- ]back",
                   r"rebounds?|foul|fouled|assists?|bucket|basket|time ?out|guard|forward|possession|steals?|turnovers?|drives?"
                   r"|rim|lane|wing|shoots?|shot|misse[sd]|boards?|screen|corner|fires|dribbles?|no good|banks?|whistle"
                   r"|(left|right) hand|(first|second) half|(first|second|third|fourth) quarter|to go|to play|unanswered"),
    "baseball": (r"strike (one|two|three)|ball (one|two|three|four)|full count|pitch(es|er)?|inning|home run|double play"
                 r"|bases loaded|ground(s|ed)? out|fly ball|line drive|strikeout|struck out|dugout|bullpen|on deck",
                 r"swing|foul|count|outs?|runner|base|batter|catcher|mound|hit"),
    "soccer": (r"free kick|corner kick|penalty kick|offside|header|goalkeeper|keeper|yellow card|red card|stoppage time"
               r"|added time|midfield|striker|through ball|in the box",
               r"cross|corner|goal|shot|ball|pass|minute|pitch|wing|touch"),
    "hockey_fr": (r"rondelle|mise au jeu|avantage num[ée]rique|d[ée]gagement refus[ée]|hors[- ]jeu|gardien|enclave"
                  r"|lancer frapp[ée]|tir des poignets|filet d[ée]sert|ligne bleue|en d[ée]savantage",
                  r"lancer|tir|arr[êe]t|p[ée]riode|zone|filet|bande|rebond|passe|but|coin|d[ée]fenseur|disque|d[ée]gage\w*"
                  r"|poteau|entraîneur|match|attaque|d[ée]fensive|offensive|patins?"),
}
LEAGUE_SPORT = {"NHL": "hockey", "NFL": "football", "NCAAF": "football", "CFL": "football", "NBA": "basketball",
                "NCAAB": "basketball", "NCAAWB": "basketball", "MLB": "baseball", "MLS": "soccer"}


# Surnames that are also everyday words can't identify a player; very common ones count for half
WORDS = set("""back best bell black book but card carry close coach cook cover drive fall field fields fire ford fox
friend glass gold good grant gray green guard hall hand hard hill home hope hunt key king knight lane law likely little
long love major mark may miles mark mills moody north page parks paul pleasant point ponder poser post power price queen
quick reach read rich rise rock rose sage sharp short small snow steel stone story strong summers swift temple tie
trusler wade walk wall ward watts wells west wheat white wise wood woods young banks branch best cash chase cross day
early early eastern faith farmer fisher golden jet joy justice lay light love marshall mercy moss noble oates perfect
place rice rivers sellers sessions shell short singletary standard starr summer sweet waters washington winter""".split())
COMMON = set("""smith johnson williams brown jones garcia miller davis rodriguez martinez hernandez lopez gonzalez wilson
anderson thomas taylor moore jackson martin lee perez thompson harris clark lewis robinson walker allen wright scott
torres hughes nelson baker adams campbell mitchell roberts carter phillips evans turner parker collins edwards stewart
morris murphy cooper richardson howard peterson bailey kelly james bennett george henry jordan ryan russell simmons
foster graham sullivan wallace cole alexander hamilton marshall murray owens reed ross ellis""".split())


def last_names(names):
    """Surnames that can be recognised in commentary."""
    out = set()
    for n in names:
        n = re.sub(r"\b(Jr|Sr|II|III|IV|V)\b\.?", "", n or "").strip().lower()
        if len(n) >= 4 and n not in WORDS:
            out.add(n)
    return sorted(out)


def roster(db, league, team_id):
    """Surnames of an ESPN team's players, read once a week."""
    if not team_id or team_id == "None" or league not in ESPN_PATH:
        return []
    key = f"roster|{league}|{team_id}"
    try:
        saved = json.loads(updates.setting(db, key, "null"))
    except ValueError:
        saved = None
    if saved and time.time() - saved["at"] < 7 * 86400:
        return saved["names"]
    j = get_json(f"{ESPN}{ESPN_PATH[league]}/teams/{team_id}/roster")
    people = [p for a in (j or {}).get("athletes") or [] for p in (a.get("items") or [a])]
    names = last_names([p.get("lastName") for p in people])
    if not names:
        return saved["names"] if saved else []
    updates.set_setting(db, key, json.dumps({"at": time.time(), "names": names}))
    return names


def players_in(text, names):
    """How many of the players are named: 1 each, 0.5 for a very common surname. The transcription misspells names,
    so close spellings of the longer ones count."""
    said = {w.lower() for w in re.findall(r"\b[A-ZÀ-Ý][\w'’-]{3,}", text)}
    whole, total, who = text.lower(), 0.0, []
    for n in names:
        if n in said or (" " in n and n in whole):
            hit = True
        else:
            hit = len(n) >= 6 and any(w[0] == n[0] and abs(len(w) - len(n)) <= 2 and w not in WORDS and
                                      difflib.SequenceMatcher(None, n, w).ratio() >= 0.84 for w in said)
        if hit:
            total += 0.5 if n in COMMON else 1
            who.append(n)
    return total, who


def sport_score(text, league, lang):
    sport = LEAGUE_SPORT.get(league.upper(), "football")
    if lang == "fr" and sport == "hockey":
        sport = "hockey_fr"
    strong, weak = SPORT_TERMS[sport]
    t = text.lower()
    s_hits = set(m.group(0) for m in re.finditer(rf"\b({strong})\b", t))
    w_hits = set(m.group(0) for m in re.finditer(rf"\b({weak})\b", t))
    return 2 * len(s_hits) + len(w_hits), sorted(s_hits | w_hits)


def classify(job, res, text):
    """Returns (verdict, detail)."""
    if res.get("err"):
        if res.get("http") in (401, 403, 451):
            return "BLOCKED", res["err"]
        return "DOWN", res["err"]
    if BLOCK.search(text):
        return "BLOCKED", "block message"
    if res.get("rms", 1) < 0.004:
        return "SILENT", f"dead air (rms {res.get('rms', 0):.4f})"
    if len(text.split()) < 5:
        return "OTHER", "no clear speech (music or noise)"
    score, terms = sport_score(text, job["league"], job.get("lang", "en"))
    own, opp = named_in(text, job.get("own", [])), named_in(text, job.get("opp", []))
    n_own, who_own = players_in(text, job.get("own_players", []))
    n_opp, who_opp = players_in(text, [n for n in job.get("opp_players", []) if n not in who_own])
    n = n_own + n_opp
    res["own"], res["opp"] = bool(own) or n_own >= 1 or n >= 2, bool(opp) or n_opp >= 1 or n >= 2
    named = own + opp + who_own + who_opp
    res["named"] = len(own) + len(opp) + n
    detail = f"sport {score} ({', '.join(terms[:6])})" + (f"; named {', '.join(named[:5])}" if named else "")
    if (score >= 4 and (own or opp)) or (score >= 3 and n >= 2) or (score >= 2 and n >= 3):
        return "GAME", detail
    if score >= 4:
        return "MAYBE", detail
    return "OTHER", detail


# ---------------------------------------------------------------- notify / reports
def notify(cfg, title, lines, tags="radio"):
    n = cfg["ntfy"]
    if not n.get("topic") or not lines:
        return
    headers = {"Title": title.encode("latin-1", "ignore").decode("latin-1"), "Tags": tags}
    if n.get("click_url"):
        headers["Click"] = n["click_url"]
    try:
        r = requests.post(f"{n['server'].rstrip('/')}/{n['topic']}", data="\n".join(lines).encode("utf-8"),
                          headers=headers, timeout=10)
        if not r.ok:
            print(f"notification refused: HTTP {r.status_code} {r.text[:120]}", flush=True)
        return r.ok
    except requests.RequestException as e:
        print(f"notification failed: {e}", flush=True)
        return False


def write_reports(cfg, db):
    rows = [dict(r) for r in db.execute("SELECT * FROM stations ORDER BY kind DESC, league, team, station")]
    rep = os.path.join(cfg["data_dir"], "reports")
    with open(os.path.join(rep, "stations.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": now_iso(), "stations": rows}, f, indent=1)
    cols = ["kind", "league", "team", "station", "verdict", "best", "tries", "last_ts", "last_game", "url", "evidence"]
    with open(os.path.join(rep, "stations.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    games = [dict(r) for r in db.execute(
        "SELECT * FROM stations WHERE best='GAME' AND kind='candidate' ORDER BY league, team")]
    with open(os.path.join(rep, "new-game-stations.md"), "w", encoding="utf-8") as f:
        f.write(f"# Candidate streams heard carrying the game from Canada\n\nUpdated {now_iso()}\n\n")
        for g in games:
            f.write(f"- **{g['station']}** — {g['team']} ({g['league']}), {g['evidence_game'] or ''}\n"
                    f"  - {g['url']}\n  - \"{(g['evidence'] or '')[:240]}\"\n")


def git_publish(cfg, db, log):
    g = cfg["git"]
    if not g.get("enabled") or not g.get("repo_dir"):
        return
    stamp = os.path.join(cfg["data_dir"], "last_push")
    if os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < 60 * g["push_every_minutes"]:
        return
    repo, br = os.path.expanduser(g["repo_dir"]), g["branch"]
    wt = os.path.join(cfg["data_dir"], "git-worktree")

    def git(*a, cwd=None, check=True):
        return subprocess.run(["git", *a], cwd=cwd or wt, capture_output=True, text=True, check=check, timeout=120)
    try:
        if not os.path.isdir(wt):
            git("fetch", "origin", cwd=repo)
            git("worktree", "add", "--detach", wt, cwd=repo)
            if git("ls-remote", "--heads", "origin", br, cwd=repo).stdout.strip():
                git("checkout", "-B", br, f"origin/{br}")
            else:
                git("checkout", "--orphan", br)
                git("rm", "-rf", "-q", ".", check=False)
        dst = os.path.join(wt, "pi-checks")
        os.makedirs(dst, exist_ok=True)
        for f in os.listdir(os.path.join(cfg["data_dir"], "reports")):
            shutil.copy(os.path.join(cfg["data_dir"], "reports", f), dst)
        git("add", "pi-checks")
        if git("diff", "--cached", "--quiet", check=False).returncode == 0:
            return
        git("-c", "user.name=FreeFanRadio Pi", "-c", "user.email=pi-checker@users.noreply.github.com",
            "commit", "-q", "-m", f"Pi station checks {now_iso()}")
        git("push", "-q", "origin", f"HEAD:{br}")
        open(stamp, "w").close()
        log(f"pushed reports to {br}")
    except subprocess.CalledProcessError as e:
        log(f"git publish failed: {(e.stderr or e.stdout or '').strip()[:200]}")


# ---------------------------------------------------------------- run
def record(cfg, db, job, verdict, detail, text, secs, clip, res):
    ts = now_iso()
    cur = db.execute("INSERT INTO checks(ts,key,kind,league,team,station,game,verdict,detail,text,secs,station_id,slug,own,"
               "opp,game_label,role,direct) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (ts, job["key"], job["kind"], job["league"], job["team"], job["station"], job["game"], verdict,
                detail, text[:1000], round(secs, 1), job.get("station_id"), job.get("slug"), int(res.get("own", False)),
                int(res.get("opp", False)), job["game_label"], job["role"], job.get("direct")))
    job["check_id"] = cur.lastrowid
    row = db.execute("SELECT * FROM stations WHERE key=?", (job["key"],)).fetchone()
    prev_best = row["best"] if row else None
    best = verdict if RANK[verdict] > RANK[prev_best] else prev_best
    bad = verdict in ("BLOCKED", "DOWN")
    streak = ((row["streak"] if row else 0) + 1) if bad else 0
    evidence, ev_game = (text[:400], job["game"]) if verdict == "GAME" else \
        ((row["evidence"], row["evidence_game"]) if row else (None, None))
    db.execute("""INSERT INTO stations(key,kind,league,team,station,url,verdict,best,tries,last_ts,last_game,
                  last_text,evidence,evidence_game,clip,streak,alerted) VALUES(?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,0)
                  ON CONFLICT(key) DO UPDATE SET url=excluded.url, verdict=excluded.verdict, best=excluded.best,
                  tries=stations.tries+1, last_ts=excluded.last_ts, last_game=excluded.last_game,
                  last_text=excluded.last_text, evidence=excluded.evidence, evidence_game=excluded.evidence_game,
                  clip=COALESCE(excluded.clip, stations.clip), streak=excluded.streak""",
               (job["key"], job["kind"], job["league"], job["team"], job["station"], job["url"], verdict, best,
                ts, job["game_label"], text[:400], evidence, ev_game, clip, streak))
    db.commit()
    return prev_best, streak, (row["alerted"] if row else 0)


def run(cfg, args):
    lock = open(os.path.join(cfg["data_dir"], "run.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another run is still going; skipping")
        return
    t_start = time.time()
    notes = []
    log = lambda m: (notes.append(m), print(m, flush=True))
    db = open_db(cfg)

    sjobs, api = site_jobs(cfg, log)
    cjobs = candidate_jobs(cfg, api, log)
    wjobs = watch_jobs(cfg, api)
    live_by_label = {g["label"]: g["game"] for j in wjobs for g in j["games"]}
    for j in sjobs + cjobs:
        live_by_label.setdefault(j["game_label"], j["game"])
    live = sorted(live_by_label.values())
    jobs = select_jobs(cfg, db, sjobs + cjobs + wjobs)
    log(f"{len(live)} live games, {len(sjobs)} site + {len(cjobs)} candidate streams, {len(jobs)} to check")
    if args.limit:
        jobs = jobs[: args.limit]

    alerts, listened, national = [], [], []
    checked = 0
    deadline = t_start + cfg["run_budget_seconds"]
    if jobs:
        for j in [x for job in jobs for x in [job, *job["also"]]]:
            for x in j.get("games") or [j]:
                x["own_players"], x["opp_players"] = (roster(db, j["league"], i) for i in x.get("ids") or (None, None))
        asr = Transcriber(cfg)
        workdir = tempfile.mkdtemp(prefix="ffr-")

        def cap(job):
            if time.time() + cfg["clip_seconds"] + 60 > deadline:
                return job, {"skipped": True}
            return job, capture(cfg, job, workdir)
        try:
            with ThreadPoolExecutor(max_workers=int(cfg["capture_workers"])) as ex:
                for fut in as_completed([ex.submit(cap, j) for j in jobs]):
                    job, res = fut.result()
                    if res.get("skipped"):
                        continue
                    text, clip = "", None
                    if res.get("wav"):
                        try:
                            audio, skip = load_audio(cfg, res["wav"], res["dur"])
                            res["rms"] = float((audio ** 2).mean() ** 0.5) if len(audio) else 0.0
                            text = asr(audio, job.get("lang", "en")) if res["rms"] >= 0.004 else ""
                            clip = save_clip(cfg, job, res["wav"], skip)
                        except Exception as e:  # keep the round going
                            res["err"] = f"transcribe: {e}"[:150]
                        finally:
                            os.remove(res["wav"])
                    for job in [job, *job["also"]]:
                        watch = job["kind"] == "watch"
                        verdict, detail = (classify_watch if watch else classify)(job, res, text)
                        secs = time.time() - res["t0"]
                        prev_best, streak, alerted = record(cfg, db, job, verdict, detail, text, secs, clip, res)
                        job["verdict"] = verdict
                        if watch and verdict == "GAME":
                            rows = same_watch_game(updates.rows_for(db, job["key"]))
                            if updates.confirmed(rows) and not updates.confirmed(rows[:-1]):
                                national.append(f"{job['station']} carries {job['game_label']} ({job['league']})")
                        listened.append(job)
                        checked += 1
                        print(f"  {verdict:7} {job['kind']:9} {job['league']:5} {job['team']} / {job['station']}: "
                              f"{detail} | {text[:100]}", flush=True)
                        # Canadian stations are never changed by the Pi: Oliver gets an alert instead
                        if job["role"] == "offered" and (job["protected"] or updates.mode(db) == "paused"):
                            if streak == 2 and not alerted:
                                alerts.append(f"{job['station']} {verdict} during {job['game']} ({detail})")
                                db.execute("UPDATE stations SET alerted=1 WHERE key=?", (job["key"],))
                            elif verdict == "GAME" and alerted:
                                alerts.append(f"{job['station']} is back: carrying {job['game']}")
                                db.execute("UPDATE stations SET alerted=0 WHERE key=?", (job["key"],))
                            db.commit()
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    secs = time.time() - t_start
    db.execute("INSERT INTO runs(ts,live,jobs,checked,secs,note) VALUES(?,?,?,?,?,?)",
               (now_iso(), json.dumps(live), len(jobs), checked, round(secs), "\n".join(notes)[-2000:]))
    db.commit()
    changes = updates.decide(cfg, db, listened, log)
    trial = updates.mode(db) == "trial"
    asks = [updates.describe(c) for c in changes if c["type"] == "ask"]
    done = [updates.describe(c) for c in changes if c["type"] != "ask"]
    if done:
        notify(cfg, f"Trial: I would make {len(done)} change(s)" if trial else f"{len(done)} station change(s)", done,
               tags="test_tube" if trial else "white_check_mark,radio")
    if national:
        notify(cfg, "National game heard", national, tags="football,radio")
    if asks:
        notify(cfg, "A question about your stations", asks + ["Answer on the status page."], tags="question")
    problem = updates.publish(cfg, db, log)
    if problem:
        alerts.append(problem)
    summary = updates.weekly(db)
    if summary:
        notify(cfg, "FreeFanRadio: your Pi's week", summary, tags="calendar")
    if alerts:
        notify(cfg, "FreeFanRadio station problem", alerts, tags="warning,radio")
    write_reports(cfg, db)
    git_publish(cfg, db, log)
    print(f"done: {checked} checked in {secs:.0f}s")


def test_url(cfg, args):
    league = args.league.upper()
    job = {"kind": "test", "league": league, "team": "", "station": "test", "url": args.url, "game": "",
           "game_label": "", "own": team_words(*(args.teams or "").split(",")), "opp": [], "lang": args.lang,
           "key": "test|" + args.url}
    workdir = tempfile.mkdtemp(prefix="ffr-")
    try:
        res = capture(cfg, job, workdir)
        text = ""
        if res.get("wav"):
            audio, _ = load_audio(cfg, res["wav"], res["dur"])
            res["rms"] = float((audio ** 2).mean() ** 0.5) if len(audio) else 0.0
            print(f"captured {res['dur']:.0f}s, rms {res['rms']:.4f}; transcribing...", flush=True)
            text = Transcriber(cfg)(audio, args.lang)
        verdict, detail = classify(job, res, text)
        print(f"\nverdict: {verdict} ({detail})\nhttp: {res.get('http')}  error: {res.get('err')}\n\n{text}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def status(cfg):
    db = open_db(cfg)
    for r in db.execute("SELECT * FROM stations ORDER BY kind DESC, (best='GAME') DESC, league, team"):
        print(f"{r['kind']:9} {r['best'] or '':7} last {r['verdict'] or '':7} {r['league']:5} "
              f"{r['team'][:22]:22} {r['station'][:26]:26} tries {r['tries']}  {r['last_ts'] or ''}")
    last = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        print(f"\nlast run {last['ts']}: {last['checked']}/{last['jobs']} checked in {last['secs']}s")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int, default=0, help="check at most N streams")
    t = sub.add_parser("test")
    t.add_argument("url")
    t.add_argument("--league", default="NHL")
    t.add_argument("--teams", default="", help="comma-separated team names, e.g. 'Bruins,Rangers'")
    t.add_argument("--lang", default="en", choices=["en", "fr"])
    sub.add_parser("status")
    sub.add_parser("warmup")
    sub.add_parser("notify-test")
    sub.add_parser("setup-github")
    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.cmd in (None, "run"):
        if args.cmd is None:
            args.limit = 0
        run(cfg, args)
    elif args.cmd == "test":
        test_url(cfg, args)
    elif args.cmd == "status":
        status(cfg)
    elif args.cmd == "warmup":
        Transcriber(cfg).model("en")
        print("speech model ready:", cfg["whisper_model"])
    elif args.cmd == "setup-github":
        err = updates.setup_github(cfg, open_db(cfg), getpass.getpass("Paste the GitHub access key (it stays hidden): ").strip())
        sys.exit("Not connected.\n" + err) if err else print("Connected. The key is saved on this Pi only.")
    elif args.cmd == "notify-test":
        if not cfg["ntfy"].get("topic"):
            sys.exit("set ntfy.topic in config.yml first")
        if notify(cfg, "FreeFanRadio Pi checker", ["Test notification: the Pi can reach your phone."]):
            print("ntfy accepted it for topic", cfg["ntfy"]["topic"],
                  "(the app only shows messages sent after you subscribed)")
        else:
            sys.exit("the notification did not go through (see the error above)")


if __name__ == "__main__":
    main()
