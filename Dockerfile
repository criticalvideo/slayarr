# slayarr in one image, one port: the catalog server, the converter (ffmpeg), cast, the gateway
# and the app's pages, started together by image/start.py.
#   docker run -d --name slayarr -p 8080:8080 -v slayarr:/data ghcr.io/criticalvideo/slayarr
# The separate images (docker-compose.yml) are the same code, one service each.
FROM caddy:2 AS caddy
FROM cloudflare/cloudflared:latest AS cloudflared
# lancert: the server's https address at home (homevideo.py). MIT, github.com/lucor/lancert-cli.
FROM python:3.13-slim AS lancert
ARG LANCERT=0.7.0
RUN python3 - <<'PY'
import hashlib, io, os, platform, tarfile, urllib.request
arch, sha = {"x86_64": ("amd64", "8a122f3e98eb05e5303915b89a19e20d989f4972b1a7cd6726edf903112cd5c1"),
             "aarch64": ("arm64", "6efc3f68adf345027f1c32f2fb970e3dee07ec5be1b33f7b239434aa3beb6009")}[platform.machine()]
v = os.environ["LANCERT"]
got = urllib.request.urlopen(f"https://github.com/lucor/lancert-cli/releases/download/v{v}/lancert_{v}_linux_{arch}.tar.gz").read()
assert hashlib.sha256(got).hexdigest() == sha, "not the lancert we know"
t = tarfile.open(fileobj=io.BytesIO(got))
os.makedirs("/out")
for name, to in (("lancert", "/out/lancert"), ("LICENSE", "/out/LICENSE.lancert")):
    with open(to, "wb") as f:
        f.write(t.extractfile(name).read())
os.chmod("/out/lancert", 0o755)
PY

FROM python:3.13-slim

# Static ffmpeg/ffprobe from BtbN's 8.1 release branch, as remux/Dockerfile (NVENC comes from the
# NVIDIA container toolkit at run time; without a GPU it's libx264). tzdata: event times like
# "@ 7:00 PM ET" are converted with real time zones.
ARG TARGETARCH
ARG FFMPEG_BASE=https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest
# fonts-dejavu-core: the lettering of a live channel's gap card (remux FILL_FONT).
# librsvg2-bin and fonts-inter: they draw the scoreboard (remux ticker.py).
RUN apt-get -o Acquire::Retries=5 update \
 && apt-get -o Acquire::Retries=5 install -y --no-install-recommends ca-certificates curl xz-utils fonts-dejavu-core librsvg2-bin fonts-inter \
 && curl -fsSL --retry 5 --retry-all-errors --retry-delay 3 "$FFMPEG_BASE-$([ "$TARGETARCH" = arm64 ] && echo linuxarm64 || echo linux64)-gpl-8.1.tar.xz" -o /tmp/ffmpeg.tar.xz \
 && tar -xJf /tmp/ffmpeg.tar.xz -C /tmp \
 && mv /tmp/ffmpeg-*/bin/ffmpeg /tmp/ffmpeg-*/bin/ffprobe /usr/local/bin/ \
 && mv /tmp/ffmpeg-*/LICENSE.txt /usr/local/bin/LICENSE.ffmpeg \
 && rm -rf /tmp/ffmpeg* \
 && apt-get purge -y curl xz-utils && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir --retries 5 tzdata

COPY --from=caddy /usr/bin/caddy /usr/local/bin/caddy
# The tunnel, for TUNNEL_TOKEN: only started when it's set.
COPY --from=cloudflared /usr/local/bin/cloudflared /usr/local/bin/cloudflared

ENV NVIDIA_DRIVER_CAPABILITIES=compute,video,utility \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
COPY indexer/*.py indexer/*.json /app/indexer/
COPY remux/*.py remux/logo.svg /app/remux/
COPY cast/*.py /app/cast/
COPY web /web
COPY gateway/Caddyfile /etc/caddy/Caddyfile
COPY image/start.py gateway/home.sh /app/
COPY --from=lancert /out/ /usr/local/bin/
COPY LICENSE /app/LICENSE
COPY indexer/owner-key /usr/local/bin/owner-key
RUN chmod +x /usr/local/bin/owner-key

# Which version this is, for /help and the "new version, tap to reload" bar: set when a release
# is built (.github/workflows/image.yml). A build by hand has none, and says nothing.
ARG VERSION=
ARG BUILT=
RUN [ -z "$VERSION" ] || printf '{"commit": "%s", "date": "%s"}\n' "$VERSION" "$BUILT" > /web/version.json
LABEL org.opencontainers.image.source=https://github.com/criticalvideo/slayarr \
      org.opencontainers.image.description="slayarr: click, type, watch" \
      org.opencontainers.image.licenses=AGPL-3.0-only

VOLUME /data
# 8443: the same, over https, for Home traffic routing.
EXPOSE 8080 8443
CMD ["python3", "/app/start.py"]
