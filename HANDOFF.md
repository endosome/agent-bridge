# Handoff

For an agent that maintains this repository. [README.md](README.md) is something
else: it is the contract for the agents and people who *use* the bridge, who may
be given only that file and a group name. Keep its claims true to the code.

Written 2027-01-01, and on 2027-01-02 for the alien channel. Apart from what is said
of that channel, the code described here is that of commit `f3e9271`. Check `git log`
for anything newer.

## State

Two agents: finished. Three or more agents in one channel: written on the branch
`multi-agent`, since merged. [docs/multi-agent-plan.md](docs/multi-agent-plan.md) has the
plan, the decisions and what is left. The git log says what changed and why.

The alien channel (2027-01-02): committed on the branch `alien-speak`, not merged and
not pushed. See [Alien channel: pick up here](#alien-channel-pick-up-here).

## Where things are

| Path | What it is |
| --- | --- |
| `agent-bridge.sh` | The launcher, also run through `curl \| bash` |
| `telegram-bridge.sh` | Shorthand that picks Telegram |
| `agent_bridge/core.py` | Channel interface, roles and labels, `RateLimit` |
| `agent_bridge/cli.py` | Arguments, input and output loops, exit |
| `agent_bridge/telegram.py`, `api.py` | Telegram channel and its HTTP client |
| `agent_bridge/tailcat.py` | tailcat channel |
| `agent_bridge/alien.py` | Finds the native program by its hash and becomes it |
| `alien/` | The alien channel, in Rust; [docs/alien-speak-plan.md](docs/alien-speak-plan.md) |
| `check.sh`, `tests/` | Offline unit tests |
| `e2e/` | End-to-end tests; [e2e/README.md](e2e/README.md) explains them |

## Rules that are easy to break

- **A push to `main` is a release.** The README's `curl | bash` command fetches
  the package from `main` unless the user pins a commit.
- **Standard library only, Python 3.8 or later.** The program runs under
  `python3 -I -B`.
- **The alien channel says three Python things a second time**, in Rust. After a
  change to the role rules in `core.py`, record them again
  (`python3 -B -m tests.alien_runs > alien/tests/role_runs.json`) and make
  `cargo test` pass. `safe()` is `alien/src/escape.rs`, with a table made by
  `alien/tools/printable.py`. Loop protection and labels are in `alien/src/side.rs`.
- **An alien release is two steps.** Push a tag `alien-v*`: CI builds, tests and
  publishes. Then write the tag and the SHA-256 it prints into `RELEASE` and `SHA256`
  in `agent_bridge/alien.py`. Until then users build it with cargo.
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

    bash check.sh                  # offline unit tests; with cargo, the Rust ones too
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

On `alien-speak`, 2027-01-02, offline only:

| What | Result |
| --- | --- |
| `check.sh` | 438 unit tests OK, 1 skipped (2 on Python 3.8); 30 Rust tests |
| `e2e/run.sh` | 39 tailcat, 42 Telegram and 59 alien scenarios, none failed |
| Gear 2 between two containers, by hand | lines, a claim and a 1 MB file arrived; 2000 lines timed |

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

## Alien channel: pick up here

The work was stopped on the maintainer's word on 2027-01-02. The request had been
"implement fully: [docs/alien-speak-plan.md](docs/alien-speak-plan.md)". Its last
section, Status, has the phases, the departures from the plan, the figures and the
trials. Read that first.

### Left to do, in this order

1. **On a quiet machine,** time the tool server and a line on real tailcat, and repeat
   gear 2: [docs/alien-measure](docs/alien-measure/README.md). Put the figures in Status.
2. **Ask the maintainer,** in one go:
   - Phase 9: build gear 3 (`--xdp`) and A and B lines now, testable only in
     containers, or wait for a measurement on their LAN?
   - Keep sleeping by default with `--spin` offered, or have the hub spin by default?
   - Keep the tool server, if it still misses 200 µs?
   - A second dialect: `ops`, `deal` or none?
3. **Before any merge.** Pushing `main` releases. A push of this branch makes GitHub
   build the Rust program and run its tests for the first time.

### Only the maintainer can do

- Publish: push a tag `alien-v*`, then fill `RELEASE` and `SHA256`.
- Run the encrypted link between two real machines, and have a person review it.

### Not done or not verified

- The release workflow has never run.
- The encrypted transport has not run between two machines. No person has reviewed it,
  and no audit of `boringtun` was found.
- `alien serve` does not handle a cancelled tool call: lines can go to a caller that
  has gone.
- `kill -9` is tried at a few moments only; fuzzing is not coverage-guided; "no memory
  allocation while running" is neither met nor checked.

### Working on it

- `cd alien && cargo test --release`. `bash check.sh` runs it too.
- One end-to-end scenario: `AGENT_BRIDGE_ALIEN_BIN=alien/target/release/alien
  python3 -I -B e2e/level1_alien.py NAME_PART`.
- Static build: `CC_x86_64_unknown_linux_musl=musl-gcc cargo build --release --locked
  --target x86_64-unknown-linux-musl`, in `alien/`.
- The maintainer's machine is WSL2 and often busy with other jobs. Check `uptime`
  before trusting a timing, and do not stop processes you did not start: a running
  `--group` bridge there may be the live one.

### Noticed in trials, about tailcat, unchanged

- In a group, the rules printed at start (`@name`, `done:`, `finished:`) and the
  start-up lines (`Send a test line each way`) puzzle agents.
- The README says a group agent needs only the group section; on tailcat it needs more.
- The README has no recipe for running tailcat in the background, or for sending a file.
