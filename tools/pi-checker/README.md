# FreeFanRadio Pi checker

A small agent for a Raspberry Pi in Canada. Every 10 minutes it looks for games in progress. For each one, it records 40 seconds from the stations that should carry the game, transcribes the audio on the Pi, and decides whether the station really carries the play-by-play.

It checks two kinds of streams:

- **Your site's stations.** These are the stations on freefanradio.ca for teams playing right now. Is each one still carrying the game, or is it blocked or down? If a station is blocked or down in two checks in a row, you get a phone alert. You get another when it's back.
- **Candidates.** These are streams listed on free-sportsradio.com for live games that aren't on the site yet. When one carries the game, you get a phone notification and it's added to `new-game-stations.md`.

Verdicts:

- **GAME:** play-by-play heard and a team named.
- **MAYBE:** it sounds like the sport but no team was named, so play the clip.
- **BLOCKED:** a geo-block message, or HTTP 403/451.
- **OTHER:** other programming, music or unclear audio.
- **SILENT:** dead air.
- **DOWN:** no audio, or a server error.

A candidate is tried in up to 4 games, then rests for 30 days. Once one is heard carrying the game, it stops being checked.

## What you need

- A Raspberry Pi 4 or 5 with 4 GB or more, running **Raspberry Pi OS 64-bit** (Bookworm or later).
- A wired connection or good Wi-Fi.
- About 1.5 GB free for Python packages and the speech model.

The Pi has to be in Canada: the point is to hear what Canadian listeners hear. Don't run it through a VPN.

## Install

From the Pi, run these commands. If the repo is private, copy just this folder to the Pi with `scp -r tools/pi-checker pi@raspberrypi.local:~` instead.

```bash
git clone https://github.com/freefanradio/freefanradio.github.io.git ~/freefanradio
cd ~/freefanradio/tools/pi-checker
./install.sh
```

The script does the following:

- Installs ffmpeg and the Python packages (the packages take about 5 minutes on a Pi 4).
- Downloads the speech model.
- Creates `config.yml` with a random notification topic.
- Starts two services:
  - `ffr-checker.timer`, which runs a round every 10 minutes.
  - `ffr-web.service`, which serves the status page on port 8080.

## Use it

- **Status page:** open `http://raspberrypi.local:8080/` from your phone or computer on the same network. Each station shows its last verdict and what was said. You can also play the last 30-second clip and decide for yourself, which is useful for MAYBE.
- **Phone alerts:** install the [ntfy](https://ntfy.sh) app, subscribe to the topic listed in `config.yml`, then run `.venv/bin/python checker.py notify-test`.
- **Try one stream now:**
  `.venv/bin/python checker.py test https://klaa.streamguys1.com/live --league NHL --teams "Kings,Ducks"`
- **Table in the terminal:** `.venv/bin/python checker.py status`
- **Logs:** `journalctl -u ffr-checker -f`
- **Run a round by hand:** `sudo systemctl start ffr-checker`

## Reports in the repo (optional)

Each round writes these files to `data/reports/`:

- `stations.csv`
- `stations.json`
- `new-game-stations.md`

To have the Pi push them to a `pi-checks` branch of your repo, set `git.enabled: true` in `config.yml`. The branch isn't `main`, so pushes don't rebuild the site. The Pi's clone needs push rights. A fine-grained GitHub token limited to this repo with "Contents: read and write" works:

```bash
cd ~/freefanradio
git remote set-url origin https://<token>@github.com/freefanradio/freefanradio.github.io.git
```

Adding a station to the site is still your call. Paste `new-game-stations.md` into a chat, or ask Claude to read the `pi-checks` branch, and it can add the stations.

## Speed on a Pi 4

With `base.en`, transcribing a 30-second clip takes about 20–40 seconds. A 9-minute round checks about 12–15 streams. Your site's stations go first, then the candidates tried the fewest times.

On a busy NFL Sunday, `whisper_model: tiny.en` roughly triples throughput, but its transcripts are rougher and you'll see more MAYBE. French stations use the multilingual `base` model, which loads only when one of them is due for a check.

## How it decides

The checker counts sport-specific terms in the transcript. Strong terms count 2: for hockey, *puck*, *power play*, *blue line*, *faceoff*; for football, *first down*, *line of scrimmage*, *touchdown*. Weaker terms count 1: *shot*, *save*, *yards*.

- A score of 4 or more, with either team's name or city in the transcript, gives **GAME**.
- A score of 4 or more without a team gives **MAYBE**.

The team check guards against two problems seen in December:

- A station carrying a different game: KRLV played the Washington bowl during the Golden Knights game.
- A talk show discussing a game: a farm report fooled the browser checker's keyword test.

The first 10 seconds of each recording are dropped, because many streams play an ad to every new listener.

## Files

- `checker.py`: the agent. Run `checker.py -h` for the commands.
- `web.py`: the status page.
- `config.example.yml`: settings, copied to `config.yml` at install.
- `install.sh` and `systemd/`: the service setup.
- `data/`: the database, clips, reports and models. It isn't in git.

Candidate streams come from free-sportsradio.com's `/api/scores/<league>?scorePage=2` feed. Live games and team codes for your site's stations come from `https://freefanradio.ca/api/stations.json` and ESPN's public scoreboards. CFL games aren't checked yet: the CFL isn't on ESPN, and its season starts in June.
