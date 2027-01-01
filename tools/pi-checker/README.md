# FreeFanRadio Pi checker

A small agent for a Raspberry Pi in Canada. Every 10 minutes it looks for games in progress. For each one, it records 40 seconds from the stations that should carry the game, transcribes the audio on the Pi, and decides whether the station really carries the play-by-play.

It checks three kinds of streams:

- **Your site's stations.** These are the stations on freefanradio.ca for teams playing right now. Is each one still carrying the game, or is it blocked or down? See "Automatic updates" for what happens then.
- **Candidates.** These are streams listed on free-sportsradio.com for live games that aren't on the site yet. Only streams the site's player can use are checked, for teams that are on the site.
- **National games.** TSN 690, TSN 1200 and TSN 1050 sometimes carry an NFL game, whoever plays. During every live NFL game, the Pi listens and works out which game it is. You get a phone message when it's sure, and the status page keeps a list by day. It never changes the site for these (`watch` in the settings).

Verdicts:

- **GAME:** play-by-play heard and a team named.
- **MAYBE:** it sounds like the sport but no team was named, so play the clip.
- **BLOCKED:** a geo-block message, or HTTP 403/451.
- **OTHER:** other programming, music or unclear audio.
- **SILENT:** dead air.
- **DOWN:** no audio, or a server error.

A candidate is tried up to 4 times, then rests for 30 days.

## Automatic updates

After each round, the Pi decides what to change on freefanradio.ca (`updates.py`):

| What the Pi hears | What it does |
|---|---|
| A new station carries the game in 2 checks, at least 8 minutes apart, with its team and the opponent both named over the two | Adds it to the team |
| A station refuses the stream twice in a row during the same game, at least 20 minutes apart | Stops offering it for that team, and keeps testing it |
| A blocked station carries the game in 2 checks | Offers it again |
| No answer on 3 different days, with nothing heard in between | Hides the station, and shows it again as soon as it answers |
| A station on the site carries the game in 2 checks | Marks it as validated: it comes before the others |
| 5 games without ever hearing the game | Asks you on your phone; you answer on the status page |

Safety:

- It starts in **trial** mode: you get "I would..." messages and nothing is published. Undo what you disagree with on the status page, then press **Turn on automatic updates**. **Pause** stops everything.
- At most 5 changes a day (`auto.max_changes_per_day`). The rest wait for the next day.
- Canadian stations are never blocked or hidden by the Pi. You get a phone alert instead.
- If most stations fail in the same round, it's probably the Pi's connection: nothing is decided.
- An undone change isn't proposed again for 90 days.
- To keep the Pi away from one station, add `pin: true` to its line in `_data/teams.yml`.
- Every Monday, a summary arrives on your phone. **If it doesn't, the Pi has stopped.**

How it reaches the site: the Pi writes `pi_updates.json` on the `pi-data` branch and asks GitHub to rebuild the site. The build adds those changes on top of `_data/teams.yml` and `_stations/` (`_plugins/pi_updates.rb`). The Pi never edits the site's files, so you publish as before. If the file is missing or wrong, the site is built without it.

### Connect the Pi to GitHub

1. On github.com: **Settings > Developer settings > Personal access tokens > Fine-grained tokens > Generate new token**.
2. Resource owner: `freefanradio`. Repository access: **Only select repositories**, then `freefanradio.github.io`.
3. Permissions > Repository permissions > **Contents: Read and write**. Nothing else.
4. Expiration: one year at most. Note the date: updates stop when it expires, and you get a phone alert.
5. On the Pi, run this and paste the key. It is saved in `data/github_token`, readable only by your user:

```bash
.venv/bin/python checker.py setup-github
```

This key can change the content of the repository, so keep it on the Pi only. If the Pi is lost, delete the key on GitHub.

### Update the Pi to a new version

```bash
cd ~/freefanradio && git pull
sudo systemctl restart ffr-web
```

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

This is only a copy of the results for reading. It isn't needed for the automatic updates.

## Speed on a Pi 4

With `base.en`, transcribing a 30-second clip takes about 20–40 seconds. A 9-minute round checks about 12–15 streams. Your site's stations go first, then the candidates tried the fewest times.

On a busy NFL Sunday, `whisper_model: tiny.en` roughly triples throughput, but its transcripts are rougher and you'll see more MAYBE. French stations use the multilingual `base` model, which loads only when one of them is due for a check.

## How it decides

The checker counts sport-specific terms in the transcript. Strong terms count 2: for hockey, *puck*, *power play*, *blue line*, *faceoff*; for football, *first down*, *line of scrimmage*, *touchdown*. Weaker terms count 1: *shot*, *save*, *yards*.

- A score of 4 or more, with either team's name or city in the transcript, gives **GAME**.
- So does a score of 3 or more with two players of the two teams named (or 2 with three players). Announcers often name the players and not the team. The rosters come from ESPN once a week; close spellings count, everyday words and very common surnames don't, or count for half.
- A score of 4 or more with neither gives **MAYBE**.

"Iowa State" doesn't count as Iowa, nor "South Carolina" as Carolina. The team check guards against problems seen in December:

- A station carrying a different game: KRLV played the Washington bowl during the Golden Knights game.
- A station listed for the wrong team: KCHE, listed for Iowa, carried Iowa State.
- A talk show discussing a game: a farm report fooled the browser checker's keyword test.

The first 10 seconds of each recording are dropped, because many streams play an ad to every new listener.

## Files

- `checker.py`: the agent. Run `checker.py -h` for the commands.
- `updates.py`: the decisions, and publishing to GitHub.
- `web.py`: the status page.
- `config.example.yml`: settings, copied to `config.yml` at install.
- `install.sh` and `systemd/`: the service setup.
- `data/`: the database, clips, reports and models. It isn't in git.

Candidate streams come from free-sportsradio.com's `/api/scores/<league>?scorePage=2` feed. Live games and team codes for your site's stations come from `https://freefanradio.ca/api/stations.json` and ESPN's public scoreboards. CFL games aren't checked yet: the CFL isn't on ESPN, and its season starts in June.
