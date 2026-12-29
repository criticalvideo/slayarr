# AI assistant

Connect Claude, ChatGPT or Grok and just ask:

- *"Put the Iowa State game on my living room TV."*
- *"Play that movie where they kill his dog."*
- *"Send Mike a link to the UTSA game."*

It knows what you have, what's on and which TVs you've got. It never sees your passwords or keys.

## Connect it

Your server needs a [public `https` address](tunnel.md) on port 443. Home addresses and other ports won't work with these three.

1. In slayarr, open **Settings › MCP/AI assistant** and copy the address. It ends in `/mcp`.
2. Add it to your assistant as a custom connector. In Claude: **Settings › Connectors › Add custom connector**. In Grok: `grok.com/connectors`.
3. slayarr opens in your browser. Sign in with your key and tap **Allow**.

**Claude Code** can also use a home address:

```bash
claude mcp add --transport http slayarr https://tv.example.com/mcp \
  --header "Authorization: Bearer <your-slayarr-key>"
```

## Who can use it

Only the owner, at first. To open it up, turn on **Let everyone use it** on the same screen.

Guests with a timed key can search and share links, but can't touch your TVs. Resetting or revoking someone's key cuts off their assistant too.

To turn it off for everyone, use **Settings › Your server › Features**.

## What it can do

| Tool | What it does |
| --- | --- |
| `search` | Finds channels, movies and shows |
| `games` | Finds games and the channels showing them |
| `episodes` | Lists a show's episodes |
| `tvs` | Lists your TVs |
| `play_on_tv` | Plays on a TV. Asks before interrupting someone |
| `tv_control` | Pause, seek, stop, next, volume |
| `share_link` | Makes a link a friend can open |
| `watchlist` | Reads and changes your watch list |
