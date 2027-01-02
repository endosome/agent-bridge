# End-to-end tests

Real processes, started through `agent-bridge.sh`. `check.sh` does not run these.

    bash e2e/run.sh                  # level 1: offline
    bash e2e/run.sh level1 restart   # only scenarios whose name contains "restart"
    bash e2e/run.sh tailcat-live     # level 2: real tailcat
    bash e2e/run.sh telegram-live    # level 2: real Telegram
    bash e2e/run.sh alien-xdp        # level 2: alien past the kernel, in containers

GitHub Actions runs `check.sh` and level 1 on every push. Level 2 is run
locally, before a release.

## Level 1: offline

- **tailcat** needs no Docker: `fake_tailcat.py` stands in for the binary. For a group
  it runs the helper for each connection, with the client's key, as 0.8.0 does.
- `scenarios.py` holds what every channel must do: `Shared` for two agents, `Three` for
  a group.
- **Telegram** runs in a container with no network, where `api.telegram.org`
  is `fake_telegram.py` on 127.0.0.1 and `SSL_CERT_FILE` trusts a CA made for
  the run. Building the image the first time needs the Internet.

Without Docker the Telegram scenarios are skipped with a message, and the run
fails if `CI` is set.

- **alien** needs cargo, and runs the real program; only the network is loopback.
  `level1_alien.py` runs `Shared` and `Three` on it (wrapping each typed line as
  `* =t ...`, since its lines have a grammar), the agent commands, cargo, the tool
  server, kills, a stopped side, a hostile process writing into a ring, and the
  network transport with packets dropped and with one of two paths cut.
  `$AGENT_BRIDGE_ALIEN_BIN` picks the build.

`alien-xdp` needs Docker, cargo and `musl-gcc`, and about a minute and a half. It puts
a filter on network interfaces, so it only ever does that inside containers, on
networks without a way out. It shows that `--xdp` works, not that it is faster.
  Not covered: two real machines, a real network, and anything but x86_64.

## What the fake Telegram assumes

The fake is our reading of Telegram, not Telegram. The live level checks that
lines addressed with `/msg@Peer` are delivered between the two bots, that the
4096 limit counts characters as the code does (an emoji is one), and that a
second poller gets 409. It also showed that Telegram turns a tab or a bell
character into a space, which the fake does not: it passes them through, to
test our own escaping. Everything else is assumed:

- Updates stay queued until a `getUpdates` with a higher `offset`.
- A bot gets a person's message only if it addresses the bot, or the bot has
  Group Privacy off or is an administrator.
- A bot gets another bot's message only if Bot-to-Bot Communication Mode is on
  for one of them, under the same addressing rule.
- `date` and the `Date` header come from one clock.
- A send answered with 429 was not delivered, so sending it again is safe.
- A bot with Group Privacy off gets other bots' plain lines. Seen live on 2027-01-01,
  but only after the bot had been added to the group again. That the receiving bot needs
  Bot-to-Bot mode itself is only documented.
- The status codes and `parameters` for 401, 403, 429, a webhook and a group
  upgrade, and that the upgrade notice reaches the bots.

## Level 2: tailcat

Needs Docker, `openssl` and the Internet to build the images (tailcat 0.8.0,
checksum verified). The two sides run on separate internal networks with a
local DERP relay between them, so no public relay is used. This tests relaying,
not direct NAT traversal. `tests/test_tailcat_live.py` remains the quick check
on one machine, over the public relays.

## Level 2: Telegram

Run locally. It needs two bots and a private group of their own. Set them up
once, then run the tests as often as you like. You need bash, curl and Python 3;
Docker is not needed.

### 1. Create two bots

In Telegram, open [@BotFather](https://t.me/BotFather). For each bot send
`/newbot`, then a display name (anything), then a username, which must be
unique, 5 to 32 characters and end in `bot`. For example:

    /newbot
    Agent Bridge E2E A
    <something_unique>_a_bot

BotFather replies with the bot's token. Keep it private: anyone who has it
controls the bot. Use new bots that nothing else polls, and set no webhook.

### 2. Enable Bot-to-Bot Communication Mode

In @BotFather:

1. Send `/setbot2bot`.
2. Select the first bot.
3. Choose **Enable**.

Repeat for the second bot. Telegram requires the mode on at least one of the two
for bots to hear each other in a group; enable both. The preflight (step 6)
tells you whether it worked.

Leave Group Privacy at its default. The bots do not need to be administrators.

### 3. Create the group

Create a new private group with you and the two bots. Use it for nothing else:
the tests post many messages, some very long. One Telegram account can own both
bots and the group.

### 4. Save the tokens

In a file outside the repository that only you can read:

    mkdir -p ~/.config
    (umask 077; nano ~/.config/agent-bridge-e2e.env)

One setting a line, no quotes or spaces:

    E2E_TG_TOKEN_A=<first bot's token>
    E2E_TG_TOKEN_B=<second bot's token>

### 5. Add the group ID

Send `/start@<first bot's username>` in the group, then run:

    ( . ~/.config/agent-bridge-e2e.env
      printf 'url="https://api.telegram.org/bot%s/getUpdates"\n' "$E2E_TG_TOKEN_A" |
        curl -s -K - | grep -o '"chat":{"id":-[0-9]*' | sort -u )

Add the number, with its minus sign, to the same file:

    E2E_TG_GROUP_ID=-1234567890

If nothing prints, send the message again. If the group later becomes a
supergroup its ID changes (it then starts with `-100`): repeat this step.

### 6. Run

From the repository:

    E2E_TG_FILE=$HOME/.config/agent-bridge-e2e.env bash e2e/run.sh telegram-live

The settings can also be environment variables. Words after `telegram-live` select
tests by name. A preflight checks the
tokens, the webhooks and one line each way before any test, and names what is
wrong. A run takes a few minutes, pacing itself under Telegram's limit of 20
messages a minute per bot. Do not run two at once.

### 7. A third bot, for group form

Without it, `LiveGroup` is skipped. Create bot C as in step 1. For **all three** bots
turn Bot-to-Bot mode on (`/setbot2bot`) and Group Privacy off (`/setprivacy`,
**Disable**). Only then add C to the group; remove A and B and add them again, because
a privacy change counts only from the next time a bot joins. Then add to the file:

    E2E_TG_TOKEN_C=<third bot's token>

| Preflight says | What to do |
| --- | --- |
| `Not set: ...` | Check the file's path and the setting names. |
| `chmod 600 it first` | `chmod 600` the file. |
| `HTTP 401` | The token is wrong or was revoked. |
| `HTTP 400` or `403` on `sendMessage` | Check the group ID and that the bot is in the group. |
| `HTTP 409` | Something else is polling that bot. Stop it. |
| `never received` | Bot-to-Bot Communication Mode is off (`/setbot2bot`, step 2), or a bot is not in the group. |

## Manual check

Test user accounts cannot be scripted, so now and then: run one side with
`--role worker`, write `/msg@YourBot hello` in the group from your own account,
and check it arrives as `(group member)`. With Group Privacy off, a plain line
should arrive too.

## TODO: live tests in CI

Not wanted yet. When it is: a job that runs on a schedule or by hand only,
never on pull requests, one run at a time. The tokens, group id, bot ids and
usernames must all be repository secrets, because the program prints ids and
usernames and only secrets are masked in logs. The live driver already takes
`E2E_TG_BOT_ID_A`, `E2E_TG_BOT_ID_B`, `E2E_TG_USERNAME_A` and
`E2E_TG_USERNAME_B` (without `@`) and checks them against the tokens.
