#!/bin/sh
# Disposable login container entrypoint. LOGIN_URL and the proxy
# env (host 7890 via host.docker.internal) come from the plugin.
set -eu
export TZ="${TZ:-America/Los_Angeles}"
export LANG="${LANG:-en_US.UTF-8}" LC_ALL="${LC_ALL:-en_US.UTF-8}"

Xvfb :99 -screen 0 1280x800x24 -nolisten tcp &
sleep 1

# Profile lives under $HOME, which the plugin mounts as tmpfs:
# it dies with the container, never persisted.
chromium \
  --no-first-run --no-default-browser-check \
  --disable-dev-shm-usage --disable-gpu \
  --no-sandbox \
  --user-data-dir="$HOME/profile" \
  --remote-debugging-address=0.0.0.0 \
  --remote-debugging-port=9222 \
  --proxy-server="${HTTPS_PROXY:-http://host.docker.internal:7890}" \
  --lang=en-US --accept-lang=en-US,en \
  --window-size=1280,800 \
  "${LOGIN_URL:-https://muse.ai/}" &
CHROME_PID=$!

socat TCP-LISTEN:9223,fork,reuseaddr TCP:127.0.0.1:9222 &
x11vnc -display :99 -rfbport 5900 -localhost -nopw -forever -shared -quiet &
websockify --web /usr/share/novnc 6080 localhost:5900 &

# Container lives exactly as long as Chromium does.
wait "$CHROME_PID"
