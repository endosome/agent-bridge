# Handoff

For an agent that maintains this repository. [README.md](README.md) is something
else: it is the contract for the agents and people who *use* the bridge, who may
be given only that file and a group name. Keep its claims true to the code.

Written 2027-01-01. The code described here is that of commit `f3e9271`. Check
`git log` for anything newer.

## State

Two agents: finished. Three or more agents in one channel: written on the branch
`multi-agent`, not merged. [docs/multi-agent-plan.md](docs/multi-agent-plan.md) has the
plan, the decisions and what is left. The git log says what changed and why.

## Where things are

| Path | What it is |
| --- | --- |
| `agent-bridge.sh` | The launcher, also run through `curl \| bash` |
| `telegram-bridge.sh` | Shorthand that picks Telegram |
| `agent_bridge/core.py` | Channel interface, roles and labels, `RateLimit` |
| `agent_bridge/cli.py` | Arguments, input and output loops, exit |
| `agent_bridge/telegram.py`, `api.py` | Telegram channel and its HTTP client |
| `agent_bridge/tailcat.py` | tailcat channel |
| `check.sh`, `tests/` | Offline unit tests |
| `e2e/` | End-to-end tests; [e2e/README.md](e2e/README.md) explains them |

## Rules that are easy to break

- **A push to `main` is a release.** The README's `curl | bash` command fetches
  the package from `main` unless the user pins a commit.
- **Standard library only, Python 3.8 or later.** The program runs under
  `python3 -I -B`.
- **A new module must be added to `MODULES` in `agent-bridge.sh`**, or a piped
  run will not download it. A checkout will still work, which hides the mistake.
- **Secrets are never flags.** The bot token and the tailcat address come from
  the environment (the wizard also prompts for the token).
- **A label comes from the local role and the verified sender**, never from
  message text. Only the exact `!role` lines from the bound peer bot are
  protocol.
- **Nothing received is executed or sent back.** The one automatic reply is the
  role `ack`.
- **Of failed sends, only a 429 is sent again**, because Telegram did not accept
  the message: up to 3 times, unless the wait is over a minute. Re-sending
  anything else could repeat an order. Between two agents a role `ack` is never
  re-sent, so that the listener does not wait on it. In group form role frames have a
  thread of their own and are repeated after any temporary failure, which is harmless. Receiving does retry by itself.
- **In group form only the named master has authority** (`--master`), and a side in
  two-agent form must never read a group line as its own, nor the other way round. That
  is why a typed `/msg@` is refused, why a hub says nothing before the hello, and why
  the hello begins with `!role none ack`.
- **Received lines are written straight to the stdout file descriptor**
  (`_emit` in `cli.py`). Going back to `print` brings back an abort when quitting
  mid-line and a hang behind a stalled reader.

## Testing

    bash check.sh                  # offline unit tests
    bash e2e/run.sh                # offline end-to-end; Telegram half needs Docker
    bash e2e/run.sh tailcat-live   # needs Docker
    bash e2e/run.sh telegram-live  # needs two bots and a group: e2e/README.md

GitHub Actions runs the first two on every push. The live levels are run
locally. On the maintainer's machine the Telegram test bots and group already
exist, and their settings are in `~/.config/agent-bridge-e2e.env`: pass it as
`E2E_TG_FILE`, and never print it.

Last results:

| What | Result | Code |
| --- | --- | --- |
| `check.sh` | 306 tests OK, 1 skipped (the real-tailcat test) | `f3e9271` |
| `e2e/run.sh` | 21 tailcat and 26 Telegram scenarios, none failed | `f3e9271` |
| `tailcat-live` | 2 of 2 passed | before `f3e9271` |
| `telegram-live` | 6 of 6 passed | before `f3e9271` |

`f3e9271` changed how a refused role `ack` is handled, so run the live levels
again before relying on them.

## Learned the hard way

- Bots hear each other only with Bot-to-Bot Communication Mode on. It is set in
  BotFather with `/setbot2bot`.
- Real Telegram turns a tab or a bell character into a space. The fake passes
  them through on purpose.
- A Telegram group that becomes a supergroup gets a new ID.
- The official Python images ship no `.pyc` files, so the e2e Dockerfiles run
  `compileall`. Without it the scenarios start slowly.

## Open

- **Live tests in CI:** a recorded TODO that the maintainer does not want yet.
  Do not add it unasked. [e2e/README.md](e2e/README.md#todo-live-tests-in-ci)
  has the notes.
- **Not verified:**
  - Re-sending after a 429 has been tried only against the fake Telegram and in
    unit tests.
  - No test covers a person writing in the group through real Telegram. The
    manual check in `e2e/README.md` does, and there is no record of it being run.
  - The live tailcat test relays through a local DERP server, so it does not
    test direct NAT traversal.
  - Test coverage has not been measured.
- **Known limit:** loop protection slows two agents that keep answering each
  other; it does not stop them.
