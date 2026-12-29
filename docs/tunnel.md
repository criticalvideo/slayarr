# Watch away from home

At home, slayarr works as it is. To use it anywhere else, or send a link a friend can open, it needs an address on the internet.

| | Good for | You need |
| --- | --- | --- |
| [Cloudflare Tunnel](#cloudflare-tunnel) | Most people. No ports to open | A domain on Cloudflare |
| [Your own domain](#your-own-domain) | Lots of video. Nothing in the middle | Ports 80 and 443 open |
| VPN (Tailscale, WireGuard) | Just your own devices | The VPN on each one. Friends can't open links |

## Cloudflare Tunnel

**Know this first:** Cloudflare [restricts video](https://developers.cloudflare.com/fundamentals/reference/policies-compliances/delivering-videos-with-cloudflare/) on its Free, Pro and Business plans, and that includes tunnels. If it decides you send too much, it may redirect your content or take other steps. It's your account and your call. [Home traffic routing](home-video.md) keeps what you watch at home out of the tunnel.

1. Have a domain on Cloudflare. If you don't, [add one](https://developers.cloudflare.com/fundamentals/manage-domains/add-site/).
2. In [Cloudflare's dashboard](https://dash.cloudflare.com/?to=/:account/tunnels), go to **Networking › Tunnels** and **Create a tunnel**.
3. It shows an install command. **Don't run it.** Copy only the token, the long run of letters and numbers at the end.
4. Put it in `compose.yaml` under `environment:`, then run `docker compose up -d`.

   ```yaml
      TUNNEL_TOKEN: "the token"
   ```

5. In the dashboard, open the tunnel's **Routes** tab: **Add route › Published application**. Pick a name, like `tv.example.com`. For **Service URL**, enter `http://localhost:8080`.
6. Open `https://tv.example.com/tv/` and sign in: type `/key`, a space, and your key.

**From now on, use this address even at home.** Links start with the address you made them at, and friends can't open a home one.

**Keep the token private.** Anyone who has it can run your tunnel.

**Not using Compose?** With `docker run`, add `-e TUNNEL_TOKEN=<the token>`. On Unraid it's a field in the template. Built from the repository: set `TUNNEL_TOKEN=` and `COMPOSE_PROFILES=tunnel` in `.env`.

**Already have a tunnel?** Skip the token. Add a route to slayarr's address, like `http://192.168.1.50:8080`.

### If it doesn't work

- **The tunnel is down.** Check `docker logs slayarr`. It's usually a mistyped token.
- **Error 502.** The Service URL has to be `http://localhost:8080`, not `https`. If you set `PORT`, use that number.
- **It asks you to log in to Cloudflare.** An Access rule covers that address. Friends can't get past it.
- **Video is slow.** It leaves on your home's upload speed. A 4K movie can need 40 Mbps.

## Your own domain

1. Point your domain at your home's public address. If it's on Cloudflare, set the record to **DNS only** (the grey cloud).
2. Forward ports 80 and 443 on your router to the server.
3. In `compose.yaml`, set `SITE_ADDRESS: tv.example.com` under `environment:`, and change the ports to `ports: ["80:80", "443:443"]`.

slayarr gets the certificate for you.
