# Casting to TVs

Tap a TV, then put your phone away. The server does the casting, so the TV keeps playing and starts the next episode by itself. Any device signed in is the remote, even away from home.

It works with **AirPlay**, **Chromecast** and **Roku**. A TV that has more than one is listed once for each. If one doesn't play well, try the other.

## Set it up

The server has to be on the same network as your TVs. (Unless you add a [railgun™](railguns.md). More on that later.)

- **Linux:** in `compose.yaml`, replace the `ports:` line with `network_mode: host`. With `docker run`, use `--network host`.
- **Mac or Windows:** keep `ports:`. Open slayarr once at the computer's own address, like `http://192.168.1.50:8080`, not `localhost`. The first search for TVs can take a minute.
- **Built from the repository:** set `COMPOSE_PROFILES=cast` in `.env`.

**A TV is missing?** Put its address in [`CAST_DEVICES`](options.md#tvs).

**Roku?** Install the free **Media Assistant** channel. Then on the TV, set **Settings › System › Advanced system settings › Control by mobile apps › Network access** to Permissive.

## Auto Cast Sports

slayarr can put games on a TV by itself. In **Settings › Auto Cast Sports**, pick a TV, your leagues and your teams.

- **Your teams go first.** Otherwise it picks the closest game, and stays until it's over.
- **It wakes the TV,** and leaves it alone if it's in use. AirPlay TVs can't say when they are, so it can take over one that's showing another input.
- **Stop it from the TV** and it stays off for the day. **Resume** brings it back.
- **Test cast** tries it now, with no game on.

**Scoreboard between games** shows scores, the next game and the weather while the TV is idle. A still picture for hours can leave a mark on an OLED TV.

![The scoreboard: the next game, live scores, what's coming up and the weather](https://slayarr.com/media/scoreboard.jpg)

## When something goes wrong

- **The channel drops out.** The TV shows a retry card and waits up to 3 minutes for it to come back. To turn that off on a device: **Settings › Fill gaps in live video**.
- **Your provider is at its limit.** slayarr warns you before a new cast knocks another TV off. Two TVs on the same live channel count as one.
