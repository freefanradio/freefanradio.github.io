#!/usr/bin/env bash
# Installs the FreeFanRadio Pi checker on Raspberry Pi OS (64-bit, Bookworm or later).
# Run from this folder as your normal user:  ./install.sh
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

if [ "$(uname -m)" != "aarch64" ]; then
  echo "Warning: this is $(uname -m). The speech engine needs 64-bit Raspberry Pi OS (aarch64)." >&2
fi

echo "== System packages (ffmpeg, Python venv, git)"
sudo apt-get update -qq
sudo apt-get install -y -qq ffmpeg python3-venv python3-pip git

echo "== Python packages (a few minutes on a Pi 4)"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

if [ ! -f config.yml ]; then
  cp config.example.yml config.yml
  TOPIC="ffr-$(head -c 8 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  HOST="$(hostname).local"
  sed -i "s|^  topic: \"\"|  topic: \"$TOPIC\"|; s|^  click_url: \"\".*|  click_url: \"http://$HOST:8080/\"|" config.yml
  echo "== Created config.yml (ntfy topic: $TOPIC)"
fi
mkdir -p data

echo "== Downloading the speech model"
.venv/bin/python checker.py warmup

echo "== Installing the systemd timer and status page"
for f in systemd/*; do
  sed "s|@DIR@|$DIR|g; s|@USER@|$USER|g" "$f" | sudo tee "/etc/systemd/system/$(basename "$f")" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable --now ffr-checker.timer ffr-web.service

TOPIC="$(sed -n 's/^  topic: "\(.*\)"/\1/p' config.yml)"
cat <<MSG

Done.
  Status page:   http://$(hostname).local:8080/   (or http://$(hostname -I | awk '{print $1}'):8080/)
  Phone alerts:  install the ntfy app, subscribe to topic "$TOPIC", then run
                 .venv/bin/python checker.py notify-test
  Try a stream:  .venv/bin/python checker.py test https://klaa.streamguys1.com/live --league NHL
  Logs:          journalctl -u ffr-checker -f
MSG
