# End-to-end tests

Real processes, started through `agent-bridge.sh`. `check.sh` does not run these.

    bash e2e/run.sh                  # level 1: offline
    bash e2e/run.sh level1 restart   # only scenarios whose name contains "restart"
    bash e2e/run.sh tailcat-live     # level 2: real tailcat
    bash e2e/run.sh telegram-live    # level 2: real Telegram

GitHub Actions runs `check.sh` and level 1 on every push. Level 2 is run
locally, before a release.

## Level 1: offline

- **tailcat** needs no Docker: `fake_tailcat.py` stands in for the binary.
- **Telegram** runs in a container with no network, where `api.telegram.org`
  is `fake_telegram.py` on 127.0.0.1 and `SSL_CERT_FILE` trusts a CA made for
  the run. Building the image the first time needs the Internet.

Without Docker the Telegram scenarios are skipped with a message, and the run
fails if `CI` is set.

## What the fake Telegram assumes

The fake is our reading of Telegram, not Telegram. The live level checks that
lines addressed with `/msg@Peer` are delivered between the two bots, that the
4096 limit counts characters as the code does (an emoji is one), and that a
second poller gets 409. **It has not been run against Telegram yet**, so until
it has, those are assumptions too, like the rest:

- Updates stay queued until a `getUpdates` with a higher `offset`.
- A bot gets a person's message only if it addresses the bot, or the bot has
  Group Privacy off or is an administrator.
- A bot gets another bot's message only if Bot-to-Bot Communication Mode is on
  for one of them, under the same addressing rule.
- `date` and the `Date` header come from one clock.
- The status codes and `parameters` for 401, 403, 429, a webhook and a group
  upgrade, and that the upgrade notice reaches the bots.

## Level 2: tailcat

Needs Docker, `openssl` and the Internet to build the images (tailcat 0.8.0,
checksum verified). The two sides run on separate internal networks with a
local DERP relay between them, so no public relay is used. This tests relaying,
not direct NAT traversal. `tests/test_tailcat_live.py` remains the quick check
on one machine, over the public relays.

## Level 2: Telegram

Needs two dedicated bots, both with Bot-to-Bot Communication Mode enabled in
@BotFather, and one group containing both. One Telegram account can own the
bots and the group. Set:

    E2E_TG_TOKEN_A, E2E_TG_TOKEN_B   the bot tokens
    E2E_TG_GROUP_ID                  the group's numeric id

or put those lines in a file readable only by you and name it in `E2E_TG_FILE`.
Nothing else may poll these bots meanwhile. A preflight checks the tokens,
webhooks and one line each way, and names what is wrong. A run takes a few
minutes and paces itself under Telegram's 20 messages a minute per bot.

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
