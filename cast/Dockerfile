FROM python:3.13-slim

# Stdlib only: the protocols (Cast, AirPlay and AirPlay 2's pairing) are in the .py files.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY server.py chromecast.py airplay.py hap.py helper.py roku.py /app/
WORKDIR /app
# The TVs it knows (devices.json), so one that's off is still there to be woken after a restart.
RUN mkdir -p /data && chown nobody /data
VOLUME /data
USER nobody
CMD ["python3", "server.py"]
