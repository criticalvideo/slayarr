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

# tzdata: event times like "@ 7:00 PM ET" are converted with real time zones.
RUN pip install --no-cache-dir --retries 5 tzdata

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
COPY access.py aliases.json autocast.py rules.json catalog.py devlog.py dvr.py skips.py epg.py epgenius.py homevideo.py logos.py mcp.py mediaserver.py normalize.py oauth.py passes.py plex.py prefs.py report.py server.py sourcesfile.py sports.py sportsfeed.py together.py updates.py usage.py wantlist.py warm.py weather.py /app/
# For an owner who lost their key: docker exec slayarr-indexer owner-key "a new key"
COPY --from=lancert /out/ /usr/local/bin/
COPY owner-key /usr/local/bin/owner-key
RUN chmod +x /usr/local/bin/owner-key
WORKDIR /app
RUN mkdir -p /data && chown nobody /data
USER nobody
VOLUME /data
CMD ["python3", "server.py"]
