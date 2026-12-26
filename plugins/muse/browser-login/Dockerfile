# One-time Muse login container: headful Chromium + Xvfb + x11vnc
# + websockify/noVNC. Build once on robo:
#   docker build -t tmuxweb-muse-login plugins/muse/browser-login
# The plugin runs it disposable (--rm, no volumes, tmpfs profile,
# read-only rootfs); destroying the container destroys the profile.
FROM debian:bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      chromium xvfb x11vnc websockify novnc \
      fonts-noto-cjk ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -u 1000 chrome

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

USER chrome
ENV HOME=/home/chrome DISPLAY=:99
# 6080: websockify/noVNC, 9222: Chromium CDP. The plugin publishes
# both on host 127.0.0.1 only and proxies them under owner auth.
EXPOSE 6080 9222
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
