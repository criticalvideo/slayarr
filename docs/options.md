# Server options

You don't need any of these to start. They go under `environment:` in `compose.yaml`, or as `-e NAME=value` with `docker run`. Run `docker compose up -d` after a change.

## Reaching it

| Name | What it does |
| --- | --- |
| `PORT` | The port inside the container (8080). With host networking, the port on your machine |
| `TUNNEL_TOKEN` | Runs a [Cloudflare Tunnel](tunnel.md) |
| `SITE_ADDRESS` | [Your own domain](tunnel.md#your-own-domain), with HTTPS on ports 80 and 443 |
| `HOME_PORT` | The port for [Home traffic routing](home-video.md) (8443) |
| `HOME_URL` | Your own `https` address at home, instead of lancert.dev's |

## TVs

| Name | What it does |
| --- | --- |
| `CAST_BASE` | The address TVs use to reach this server, like `http://192.168.1.50:8080` |
| `CAST_DEVICES` | TVs to look for by address, or a network like `192.168.1.0/24`. Separate with commas |

## Recording

Recordings are saved in `data/recordings` and kept until you delete them. To use another drive, add a volume: `/mnt/big/recordings:/data/recordings`. When the disk is nearly full, recording stops and nothing gets deleted.

| Name | What it does |
| --- | --- |
| `DVR_MAX_GB` | Delete the oldest recordings past this size (no limit) |
| `DVR_KEEP_DAYS` | Delete recordings after this many days (never) |
| `FEATURE_DVR` | `0` turns recording off |

## Everything else

| Name | What it does |
| --- | --- |
| `PUID`, `PGID` | Who the server runs as, and who owns `/data` |
| `ADMIN_KEY` | Sets the owner's key here instead of in the browser |
| `LANGS` | Languages to rank first, like `en,es` |
| `MAX_SESSIONS` | How many videos it converts at once (4) |
| `UPDATE_CHECK` | `0` stops the daily check for a new version |
| `DISCORD_WEBHOOK` | Posts Watch Together parties to a Discord channel |
| `SPORTS_PASS` | A Premium pass you've been given |
| `FEATURE_<NAME>` | `0` locks a [feature](reference.md#feature-names) off for everyone |

The full list is in [`.env.example`](../.env.example). Building from the repository instead of the image is in the [README](../README.md#quick-start).
