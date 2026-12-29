# Commands

Type these in the search box. Start with `/` and slayarr suggests the rest. Most are in **Settings** too.

## Search and lists

| Command | What it does |
| --- | --- |
| `/pin <search>`, `/unpin <search>` | Keep a search on LIVE, or remove it |
| `/pins` | Your pinned searches |
| `/alias <word> <a,b,…>`, `/unalias <word>` | Teach it a word, like `/alias stros astros` |
| `/aliases` | Your aliases |
| `/want <name or link>` | Add to your watch list |
| `/list` | Your watch list |
| `/siri` | Set up "Hey Siri, add to slayarr" |
| `/catchup on \| off` | On LIVE, only channels you can rewind |

## How it looks and plays

| Command | What it does |
| --- | --- |
| `/art on \| off` | Posters and logos. Off is fastest |
| `/lang all \| mine` | All languages, or yours first |
| `/market <city or state>` | Your local stations first on SPORTS. `/market off` clears it |
| `/odds on \| off` | Betting lines |
| `/odds analytics on \| off` | Kalshi's win chances in the player |
| `/sheet on \| off` | The sports panel under the player |
| `/gaps on \| off` | Wait when a live channel drops out |
| `/autocast` | Set up Auto Cast. Add `on`, `off`, `resume`, `status` or `test` |

## This device

| Command | What it does |
| --- | --- |
| `/key <key>` | Sign in |
| `/invite` | Make an invite link. It signs in whoever opens it |
| `/logout` | Sign out and clear this device |
| `/watched clear` | Forget what you watched |
| `/sync` | Get the latest lists now |
| `/sources` | Your sources |
| `/guide` | How fresh the TV guide is. In the apps with no server: `update`, `wifi`, `cellular` or `manual` |
| `/premium` | Premium |
| `/tips` | Show the tips again |
| `/help` | Every command |

## For the owner

| Command | What it does |
| --- | --- |
| `/users` | Everyone with a key |
| `/users add <name> [<time>]` | A new key and its invite link. `12h` or `7d` makes it run out |
| `/users reset <name>` | A new key. The old one, and links made with it, stop |
| `/users revoke <name>` | Cut someone off |
| `/invite 12h` | A guest link that runs out |
| `/sessions` | Who's watching. `/sessions stop <id>` ends one |
| `/usage [day \| week \| month]` | How many provider connections were in use |
| `/admin` | Features, for everyone |
| `/admin <feature> on \| off` | Switch one |

### Feature names

| Name | What it is |
| --- | --- |
| `kalshi` | Kalshi's win chances |
| `server_audio` | Clear voice, night mode, louder, EQ |
| `catchup` | Rewinding live channels |
| `list` | Watch lists |
| `together` | Watch together |
| `skips` | Skip intro and credits |
| `skips_listen` | Find intros by listening, when nobody has marked them |
| `mcp`, `mcp_users` | AI assistant, and for everyone or only the owner |
| `autocast` | Auto Cast |
| `dvr` | Recording, for everyone or only the owner |
| `loading_card` | A "Starting" card on the TV while a channel loads |

To lock one off, set `FEATURE_<NAME>=0` in the [server's options](options.md).

### Finding a problem

| Command | What it does |
| --- | --- |
| `/logs` | Recordings from the player's debug panel. `/logs clear` empties them |
| `/admin debug on 12h` | Detailed server logs for a while |
| `/server <url>` | Use a server at another address |
| `/bench` | Times each step at startup. Apps with no server only |
