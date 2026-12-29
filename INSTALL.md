# Install slayarr

You need a machine that stays on, with Docker. slayarr is one container and one folder of data.

## Docker Compose

Make a folder, and save this in it as `compose.yaml`:

```yaml
services:
  slayarr:
    image: ghcr.io/criticalvideo/slayarr
    container_name: slayarr
    restart: unless-stopped
    ports: ["8080:8080", "8443:8443"]   # for Chromecast and AirPlay TVs: delete this line and add  network_mode: host
    volumes: ["./data:/data"]
    environment:
      PUID: "1000"              # who owns the data folder (Unraid: 99 and 100)
      PGID: "1000"
      # TUNNEL_TOKEN: ""        # to watch away from home with a Cloudflare Tunnel: slayarr.com/docs/?p=tunnel
    # gpus: all                 # an NVIDIA GPU, for the rare video that has to be re-encoded
```

Start it from that folder:

```bash
docker compose up -d
```

Then open `http://<this machine>:8080/tv/`.

**Casting to TVs?** On Linux, make the `network_mode: host` change now. On a Mac or Windows, see [Casting](docs/casting.md#set-it-up).

## First time you open it

1. **Choose a key.** It's your owner password: 8 characters or more.
2. **Add a source:** your IPTV playlist, Plex, Jellyfin or Emby.
3. **Pick your city,** for local stations. Then start typing.

Away from your home network, or on Docker Desktop, it asks for a setup code first. It's in the log:

```bash
docker logs slayarr 2>&1 | grep "setup code"
```

## Updating slayarr

```bash
docker compose pull && docker compose up -d
```

Your setup stays in `./data`, and recordings in `./data/recordings`. slayarr checks GitHub once a day and tells you when there's a new version.

## Other ways to install

**Synology, Portainer, TrueNAS, CasaOS, Dockge:** paste the same file. Update with the app's own button.

**Unraid:** fetch the template in Unraid's terminal, then go to **Docker › Add Container › Template › slayarr**. For TVs, set Network Type to Host.

```bash
wget -O /boot/config/plugins/dockerMan/templates-user/my-slayarr.xml https://raw.githubusercontent.com/criticalvideo/slayarr/master/unraid/slayarr.xml
```

**One command, no file:** use `--network host` in place of both `-p` for TVs.

```bash
docker run -d --name slayarr --restart unless-stopped -p 8080:8080 -p 8443:8443 -v slayarr:/data ghcr.io/criticalvideo/slayarr
```

To update that one, run this, then the same `docker run` again:

```bash
docker pull ghcr.io/criticalvideo/slayarr && docker rm -f slayarr
```

## Lost your key?

Set a new one from the server:

```bash
docker exec slayarr owner-key "a new key"
```

## Next

- [Add your sources](docs/sources.md)
- [Watch away from home](docs/tunnel.md), and send links to friends
- [Server options](docs/options.md): ports, recording space and the rest
