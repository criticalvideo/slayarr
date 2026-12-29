FROM python:3.13-slim

# Static ffmpeg/ffprobe from BtbN's 8.1 release branch (same major/minor that
# Dispatcharr pins). NVENC is loaded at runtime from the NVIDIA container
# toolkit's driver libraries; without a GPU the sidecar falls back to libx264.
# The ARM build is for an Apple Silicon Mac, where the x86 one won't run.
ARG TARGETARCH
ARG FFMPEG_BASE=https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest

# fonts-dejavu-core: the lettering of the card a live channel shows while its provider sends nothing
# (FILL_FONT). Retries: a download that fails once (a DNS hiccup, a reset) shouldn't fail the build.
RUN apt-get -o Acquire::Retries=5 update \
 && apt-get -o Acquire::Retries=5 install -y --no-install-recommends ca-certificates curl xz-utils fonts-dejavu-core librsvg2-bin fonts-inter \
 && curl -fsSL --retry 5 --retry-all-errors --retry-delay 3 "$FFMPEG_BASE-$([ "$TARGETARCH" = arm64 ] && echo linuxarm64 || echo linux64)-gpl-8.1.tar.xz" -o /tmp/ffmpeg.tar.xz \
 && tar -xJf /tmp/ffmpeg.tar.xz -C /tmp \
 && mv /tmp/ffmpeg-*/bin/ffmpeg /tmp/ffmpeg-*/bin/ffprobe /usr/local/bin/ \
 && rm -rf /tmp/ffmpeg* \
 && apt-get purge -y curl xz-utils && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

ENV NVIDIA_DRIVER_CAPABILITIES=compute,video,utility \
    PYTHONUNBUFFERED=1

COPY server.py keyframes.py ingest.py dvr.py ticker.py logo.svg start.sh /app/
CMD ["sh", "/app/start.sh"]
