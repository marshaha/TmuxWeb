# One-time Muse login container: headful Chromium + Xvfb + x11vnc
# + websockify/noVNC. Build once on robo:
#   docker build -t tmuxweb-muse-login plugins/muse/browser-login
# The plugin runs it disposable (--rm, no volumes, tmpfs profile,
# read-only rootfs); destroying the container destroys the profile.
FROM debian:bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      chromium xvfb x11vnc websockify novnc \
      fonts-noto-cjk ca-certificates tzdata locales \
 && sed -i 's/^# en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen \
 && locale-gen en_US.UTF-8 \
 && ln -snf /usr/share/zoneinfo/America/Los_Angeles /etc/localtime \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -u 1000 chrome

# socat in its own layer: CDP forward, and rebuilds stay cheap.
RUN apt-get update \
 && apt-get install -y --no-install-recommends socat \
 && rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 755 /usr/local/bin/entrypoint.sh

USER chrome
ENV HOME=/home/chrome DISPLAY=:99 \
    TZ=America/Los_Angeles LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8
# 6080: websockify/noVNC, 9223: socat -> Chromium CDP 9222
# (Chromium binds CDP to container loopback only). The plugin publishes
# both on host 127.0.0.1 only and proxies them under owner auth.
EXPOSE 6080 9223
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
