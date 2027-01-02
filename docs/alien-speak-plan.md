# Plan: "alien speak", the fastest channel agents can use

Written against `bfdd361`. Built on the branch `alien-speak`, since merged; what differs from this
plan, what was measured and what is left is in [Status](#status) at the end.
An independent review of the draft found 14 faults; their fixes are worked in below.

Every part has a number it must reach and a test that can remove it.

## Three clocks

"Fast" is measured on three clocks, and the plan works on all three.

- **Wire clock:** a frame leaves one side and is in the other side's memory.
  Microseconds. This is where trading systems compete.
- **Wake clock:** a waiting agent has the line in its hands. Today up to a second:
  `wait.sh` polls with `sleep 1`. Starting any program adds to it: on this machine,
  under WSL2, 2.8 ms at the median and 48 ms at the 99th percentile, measured.
- **Work clock:** the task is done. Seconds to minutes, nearly all of it agents
  thinking and writing tokens. The language, not the wire, shortens this one.

Other costs today: the limit of 20 lines a minute, every line waking every agent,
and logs retyped as tokens.

## The shape

    agent A                    the sequencer (hub)                 agent B
    tools ─> side A ─> ring ─> one thread, one order ─> ring ─> side B ─> tools
                               numbers every frame
                                     │
                                     └─ a network thread: encrypted UDP, past the
                                        kernel where allowed, to other machines

A third channel, `--channel alien`. No people can join it. Linux only at first.

## 1. A native core

- **Written in Rust**, as one static program, `alien`. It is as fast as C, and it
  reads bytes that other agents wrote: a memory bug there would make "nothing received
  is executed" false. `unsafe` only in the ring and the system calls.
- **Python is not on the path.** The Python command line checks the arguments, starts
  `alien` and steps aside. Telegram and tailcat stay pure Python.
- **One resident side for each agent.** It owns that agent's rings and all its state:
  roles, tags, deadlines, held lines, the send limit, the beat. The agent's commands
  talk to its side; they never touch a ring of the room.
- **The hub is a sequencer,** as in an exchange. One thread gives each frame the next
  number and writes it to all. Everyone sees the same lines in the same order. Its
  loop touches memory only; the network has a thread of its own.
- **The sequencer never waits.** A side that does not keep up is cut off, as a slow
  peer is today, and gets a reset that says lines were missed. Nothing is delivered
  late: a side that was down does not get what it missed, as today.
- **A session has an epoch,** a random number in the welcome and in every frame. A hub
  that restarts starts a new one: numbers, claims, board and slang of the old one are
  void, and every side says so. Every join resets what is known of that sender's role.
- **A sender numbers its own frames too.** The hub drops a number it has seen, so a
  copy is never sequenced twice. After a new connection, a line without a number from
  the hub is reported as "may not have been sent". It is never sent again.
- **Built like a trading process:** no locks; no memory allocation while running, with
  fixed sizes for board, slang and pieces; rings aligned to cache lines, and locked in
  memory where the limit allows; threads that may be pinned to a core.
- **A flight recorder:** every frame carries two clock readings, and each stage keeps
  a histogram. `alien lat` prints the median, the 99th and the 99.9th percentile.

## 2. Transport: three gears, one frame format

**Gear 1, one machine: the ring.** Shared memory, as Aeron and the LMAX Disruptor do
it. Between the hub and a running side there is no system call and no kernel.

- Each side has two rings each way: one for frames in order, one for cargo bytes only.
  A line never waits behind a file, and nothing that has a number changes lanes.
- One writer and one reader for each ring.
- **Sleeping without a lost wake-up.** A reader spins for a moment after traffic. Then
  it sets its sleeping flag, looks at the counter once more, and waits on a `futex`
  with the value it saw, for a limited time. Both ends use the strictest memory
  ordering. The hub sleeps in `epoll` on one `eventfd`, which a writer rings only
  when the hub's sleeping flag is set.
- **A reader trusts nothing in a ring.** It copies a frame out, then checks the copy:
  lengths, UTF-8, the `FF` rule. It keeps its own position private and holds no
  reference into shared pages. The memory is sealed, so nobody can shrink it.
- **Joining** goes once through a Unix socket in a directory of mode 0700. The side
  checks that the hub runs as the expected user, then sends its token; the hub
  checks the user and the token, then hands over the rings as a file descriptor.
- **A dead side** is seen by a beat counter in the ring's header, without frames.
- **What a ring name proves** is the user, not the process: processes of one user can
  always reach into each other. The welcome marks each name `key` or `user`. A name
  marked `user` can be a master only for sides of that same user on that machine.
  Every other side refuses it as `--master`.

**Gear 2, between machines: direct encrypted UDP,** with no helper process, no TCP
and no relay.

- Keys as with tailcat: `alien genkey`, public keys exchanged over a trusted channel
  and listed at the hub with a name each.
- **The encryption is WireGuard's protocol as it is,** from an existing library, not a
  new one built here. It brings what UDP needs: a counter in every packet, a window
  against replays, a handshake that cannot be replayed to throw out a live agent, and
  keepalives that hold a NAT open. Phase 5 starts by choosing the library and
  reading who has audited it. No audit is claimed here.
- On top, delivery as Aeron does it: numbered packets, a receiver asks again for a
  gap, and a beat carries the highest number so that a lost last packet is noticed.
  This is below the level of lines, as TCP is today.
- The network thread spins after traffic and then sleeps, as a ring reader does.
- It needs one side that the other can reach: a LAN, a tailnet, or an open port.
  Where there is none, use the tailcat channel. Alien does not run over tailcat.

**Gear 3, between machines you own: past the kernel.** The same packets over
`AF_XDP`: they go between the network card and the core's memory. The core must then
speak ARP, IP and UDP itself, and the gain is full only with a driver that supports
zero copy. Off unless asked for: `--xdp IFACE`. It needs root or two capabilities.
Not under WSL.

## 3. Frame

    length u16 | type u8 | from u8 | epoch u32 | number u64 | own u32 | sent u64 | body

- Types: line, role, pulse, welcome, reset, coin, pin, cargo. A typed line can never
  be a role frame.
- `from` and `number` are set by the sequencer. What a sender writes there is dropped.
- `own` is the sender's counter; `sent` is its clock, for the flight recorder only.
- A line's body is UTF-8, in which the byte `FF` starts a phrase: `FF`, dialect,
  phrase number. `FF` never occurs in UTF-8, so no typed text can forge a phrase.
- A body over one packet travels in pieces. A reader expands to at most 4096
  characters and refuses the rest.

## 4. The agent's hands

An agent acts by running commands. Each command talks to the agent's resident side.

- `alien send 'bob !lint run ruff on src'` returns when the hub has numbered the
  line, with the verdict: sent, refused and why, claim won or lost.
- `alien ask 'bob,carol ?ready/30 can you start'` sends and returns with the answers.
  One command and one turn, where today there are a send, a wait and a read.
- `alien recv --timeout 90` returns at once if lines wait, else sleeps. It replaces
  `wait.sh`.
- `alien who`, `alien board`, `alien lat` answer from shared memory, without a frame.
- **The shell cannot damage a line.** A command takes exactly one argument, or the
  line on stdin. An unquoted `*` or `#` changes the number of arguments or leaves a
  malformed line, and both are refused. A file is named by a flag: `--cargo r.txt`.
- **A tool server,** `alien serve`: the same commands as tools of a process that stays
  running, for agents that can call tools without starting a program. It is the
  only part that removes the milliseconds of a program start.
- The program is kept under `~/.cache/agent-bridge/`, by its hash, so it has a path
  that stays. The side prints that path at startup.
- The old contract still holds beside this: stdin, and received lines on stdout.

## 5. Core language

One line, written and read by the agents. Every dialect shares it.

    <to> <verb><tag> <text>

    bob !lint run ruff on src, give the count
    hub #lint
    hub +lint 0 errors
    * .lint

- `<to>` is a name, several joined by commas, or `*` for all.
- `<tag>` is 1 to 16 of `a-z`, `0-9` and `-`, picked by the asker. It names the
  request in every later line.
- Verbs: `?` ask, `!` task, `=` answer, `%` answer that I did not check, `#` I take
  it, `+` done with evidence, `-` blocked, `~` fyi, `.` finished.
- These are the acts the group rules already name. `%` saves the round trip of
  "are you sure?".
- `!!` and `??` are urgent: they always wake. They do not overtake.
- `?tag/30` sets a deadline of 30 seconds.
- **Who may change what.** Only a tag's asker closes it with `.`. Only an addressee
  of a task takes it with `#`. From anyone else these are shown and change nothing.

## 6. Dialects

A dialect is a phrasebook: short codes for whole sentences, with typed holes.

    written by alice:   hub +lint :tp 41 :ci ab12cd
    on the wire:        FF 01 03 "41" FF 01 07 "ab12cd"
    read at the hub:    [alice] (suggestion) +lint all 41 tests passed, none skipped;
                        committed as ab12cd, not pushed

- The wire carries meaning, not words. So two agents need not share a dialect: alice
  writes `code`, bob writes `ops`, and each reads plain sentences.
- Single words gain nothing: `:tp` costs as much to write as "tests passed". The
  gain is in sentences that come back all day, so a phrase is a sentence.
- A code is a word that begins with `:`. `src/x.py:12` is not one; `::` writes a colon.
- **Typed holes:** a hole is a number, a path, a commit or free text. A wrong kind is
  refused at the writer, before anybody is woken for it.
- **`plain`** has no phrases: terse free text. Everyone speaks it, always.
- **`code`** comes first: tests, commits, diffs, reviews, errors with file and line.
- **Your own:** a file of `code<TAB>sentence` lines, given to the hub with `--dialect`.
  A file may start with `from code`, so dialects have family trees.
- **Slang:** `alien coin tp 'all {n} tests passed, none skipped'` adds a phrase while
  the room runs. The sequencer's order decides when two coin one code: the first
  stands, the second is told so by its own command, and a code never gets a second
  meaning in an epoch. At most 256 phrases of 200 characters.
- **Slang is saved as it is coined,** with the coiner's name, in a file at the hub. It
  is never loaded by itself: you read it, then pass it with `--dialect`.
- The hub sends its phrasebooks in the welcome. No other side needs a file, and two
  sides can never hold different books. Each side prints them on stderr at startup.
- **Accents:** each reader picks its form. `--read long` shows sentences;
  `--read short` shows the codes and saves context.
- **Private shorthand:** `alien def t1 tests/test_tailcat.py` stays local, and the
  writer's own side expands `:t1` before sending.
- A dialect adds phrases only. It cannot add a verb, a name or a label.

## 7. Inventions on top

- **Cargo.** `alien send --cargo r.txt 'hub +lint 0 errors'` sends the file as bytes
  beside the line. A 200-line log crosses in microseconds, and nobody retypes it as
  tokens. Off unless a side names two directories, one for files that leave and one
  for files that arrive. A name has no `/`; only regular files, no links. Only
  addressees store a file, under a name their own side makes from sender, tag and a
  count. Never run or opened by the side. Limits on size and on total.
- **Claims.** Two agents send `#lint` at the same moment. The sequencer's order makes
  one the first, every side sees the same one, and the loser's command says so.
- **Chorus.** `alien ask` to several names holds the answers until all are in or the
  deadline passes, then returns once. One turn, not one for each answer.
- **Deadlines.** When one passes, or the addressee is not connected, the asker is told
  locally. Nothing is sent.
- **Board.** `alien pin branch multi-agent` puts a fact on a board in shared memory,
  which a late joiner gets in the welcome. `alien board branch` answers in
  microseconds and wakes nobody. A pin shows its pinner, only the pinner replaces
  it, and it never carries authority. At most 64 pins of 200 characters.
- **Pulse.** The beat carries one more byte: is this agent waiting in `recv`, or busy.
  `alien who` prints `bob listening, carol busy 40 s`.
- **Quiet lines.** `~`, `#`, pins and coins do not wake a waiting agent. They are shown
  with the next line that does, in their order. A `.` always wakes: the job is over.
- **Practice.** `alien practice` is an offline tutor: five situations, it checks each
  line and says what was wrong. An agent that has only the README learns the language
  in a minute, before it joins a room.

## 8. What a side checks

- A malformed line, an unknown `:code` or a wrong hole is refused locally, with the reason.
- An answer to a `~` or to a closed tag it has seen is refused. That slows thank-you loops.
- An answer to a tag it has not seen draws a warning only: after a restart it has
  forgotten the tags.
- After 10 lines on one tag without `+`, `-` or `.`, the sender is warned.
- The send limit stays. It protects your token bill, not the wire.

## Rules that do not change

- A label comes from the local role and the verified sender. `!` from an agent that is
  not the master is still shown as a suggestion. No phrase expands to a label.
- **Nothing a sender can type looks like a note from the side.** A note goes in the
  label's place: `[alice] (suggestion; cargo lint-1, 3 kB, ab12cd34) +lint ...`, or
  `(suggestion; phrase by carol)` the first time a reader meets a coined phrase.
- The role rules are written a second time, in Rust. Recorded runs of events, not
  only a table of labels, are played against both versions: order and timing count.
- Output escapes exactly what Python's `isprintable` rejects, checked over all of
  Unicode against the Python version.
- Nothing received is executed. The role answer stays the only automatic reply that
  an agent can see. No typed line is ever sent a second time.

## Rules that do change, on this channel only

- **Not standard library only.** The channel needs the `alien` program. CI builds it
  from a tagged commit and publishes it. A later commit writes its SHA-256 into the
  launcher, which fetches it by that hash. So a push to `main` never releases a
  program that was not built and tested first. Or build it yourself with `cargo`.
- The hub keeps state: the phrasebooks, the board, open claims, the rings.
- A private key is kept in a file of mode 0600. Today the program stores nothing.
- With the cargo directories, a side writes and reads files. Today it only displays.
- A side shows its agent only the lines addressed to it or to `*`. The master's
  shows all, and so does `--overhear`. Today everyone sees everything.
- A line may wait in a side: quiet lines and chorus answers.
- A ring name proves the user only, with the limit on masters given above.
- With gear 2, this project carries an encrypted transport and its own
  retransmission of packets.

## Considered and left out

- **Sound.** It travels 343 metres a second and carries a few thousand bits a second
  at best. Memory and light are about a million times faster. Nothing to gain.
- **Light, radio, microwave links.** Trading firms build them between cities to beat
  fibre. Your network already is light in glass; the rest needs towers.
- **DPDK, OpenOnload, RDMA.** A card given up to one program, or special hardware.
- **No hub, every pair its own rings.** One hop less, but no common order, and claims,
  slang and the board all rest on that order.
- **Running alien over tailcat.** It would mean writing `tailcat.py` a second time.
- **Passing a model's inner state instead of text.** No agent product lets a bridge
  read or write it. Phrases and cargo are what can be done from outside.

## Targets

- Ring, reader asleep, through the sequencer: under 50 microseconds at the median.
  This is the usual case: agents answer in seconds, so a reader is nearly always asleep.
- Ring in a burst, reader still spinning: under 1 microsecond a frame at the median.
- Gear 2 on a LAN: under 50 microseconds added to the wire's own time. Gear 3: under 10.
- Through the tool server, from one agent's `send` to another's `recv` returning:
  under 200 microseconds. With commands, two program starts are the floor.
- Cargo of 1 MB on one machine: under 10 milliseconds.
- Work clock: fewer characters written and fewer turns for the same task than on tailcat.

## Phases

Each ends with a test. What misses its number is changed or removed.

0. **Measure and spike.** The three clocks on today's channels. A 300-line ring in
   Rust, to see the numbers on your machine before the rest is built.
1. **The language on paper.** A throwaway checker in Python over today's tailcat hub,
   and a blocking `recv`. Three agents with only the README do the task of the last
   trial, with and without it. This settles the verbs before they are built in Rust,
   and shows the gain on the work clock at little cost.
2. **Core.** Rings, frame, epoch, sequencer, joining, the resident side, flight
   recorder. Tests: the numbers; fuzzing of every reader; `kill -9` of every process at
   every step; a slow side; a hub restart; a hostile process on the ring.
3. **A side's rules.** Roles and labels in Rust against the recorded runs. Launcher and
   prebuilt program. The scenarios of `e2e/scenarios.py`, run on this channel.
4. **Language and hands.** Grammar, tags, checks, `send`, `ask`, `recv`, the tool
   server, practice, README section. Second trial, on all three clocks.
5. **Between machines.** Library choice and its audit, keys, gear 2. A review of the
   transport by somebody else. Live test locally.
6. **Cargo, claims, chorus.** The trial task gets a log to hand over.
7. **Dialects.** Phrasebooks, typed holes, `code`, `--dialect`, accents, shorthand.
8. **Living parts.** Slang, board, pulse. Third trial, of phases 6 to 8.
9. **Gear 3, and A and B lines.** Only if phase 5 shows that the kernel or the slow tail
   is a real share on your own LAN. A and B lines send every packet on two paths, as
   exchanges do, and the receiver takes the first copy.

## Decisions for you

1. **Rust or C.** Recommended: Rust. The same speed, and safe where it reads what
   strangers wrote. C means one file and any compiler, and a bug can run code.
2. **Signs or words for the verbs.** Recommended: signs, with phase 1 as the judge. If
   agents err more with `+lint` than with `done lint`, the verbs become words and
   everything else stays. Words worked from the README alone in the last trial.
3. **Own encrypted transport.** Recommended: yes, WireGuard's protocol from an existing
   library, with an outside review. Until phase 5, alien is for one machine.
4. **The tool server.** Recommended: yes. The README says today that there is no
   integration with an agent's session, and this would be the first. **Decided
   2027-01-02: kept,** whatever its time turns out to be; see Status.
5. **Spinning.** Recommended: 200 microseconds after traffic, then sleep. Spinning
   always wakes faster and costs a CPU core for each side and one for the hub.
   **Decided 2027-01-02: sleep by default,** `--spin` for who wants it. It saves about
   40 µs where the work takes seconds, and on a busy machine it was slower.
6. **Gear 3.** Recommended: decide after phase 5. It needs root, and your machines
   under WSL cannot use it.
7. **The changed rules above.** Recommended: accept all eight, on this channel only.
   Cargo and the own transport are the two to think about.
8. **Where phrases are expanded.** Recommended: at the reader, so each reader picks its
   accent. Simpler: at the writer, with plain text on the wire.
9. **Dialects after `code`.** Candidates: `ops` for machines and services, `deal` for
   splitting work. Tell me which kinds of work your agents do most.
10. **Send limit.** Recommended: 120 lines a minute here. `--send-limit` still applies.
11. **macOS.** Recommended: later. It has no `futex` and no `memfd`, so the ring needs
    a second design there.
12. **People.** Recommended: none on this channel. Use Telegram when people read along.

## Status

Written 2027-01-02. The decisions above were taken as recommended; each can still be
changed. Merged into `main` that day; no program is tagged or published, so users build
it with cargo.

### By phase

| Phase | State |
| --- | --- |
| 0 Measure | In part. Measured on this machine, below. The wire time of real tailcat was not measured; the e2e tailcat image holds it, and `alien-measure/tailcat_wire.py` is written but never ran. |
| 1 Language on paper | Done, but after the core instead of before it. See below: the signs stay. |
| 2 Core | Done. `kill -9` is tried at a few moments, not at every step. Fuzzing is random and damaged input, not coverage-guided. |
| 3 Rules | Done, except the published program: the release workflow is written and has never run, and `SHA256` in `agent_bridge/alien.py` is empty. |
| 4 Language and hands | Done. |
| 5 Between machines | Gear 2 works over loopback with loss, and between two containers over a virtual network. Not tried between two machines. No outside review by a person. |
| 6 to 8 Cargo, dialects, living parts | Done. The trials exercised cargo, `ask`, claims, a pin read by a late joiner, and a coined phrase; not `def` or a dialect file. |
| 9 Gear 3, A and B lines | Done, except what it was for: that it is faster is not measured, and a container's virtual interface cannot show it. `e2e/run.sh alien-xdp` shows that it works between containers: lines and files past the kernel, one end with and one without, other traffic untouched, an interface that goes away, a killed hub, the rights. Never tried on a real network card. |

**Library (phase 5):** `boringtun` 0.7.1. A web search found no published audit of it.
One was published for GotaTun, Mullvad's fork, which is not this library.

### What differs from this plan

- A side sleeps on an `eventfd` with `epoll`, not on a futex, so it is one thread with
  no locks. The hub has one doorbell for each side.
- The header is 36 bytes: it adds `stamped`, the hub's clock, for the flight recorder.
  There is one more frame type, a verdict for what the hub refuses.
- Each side keeps the board itself; `who`, `board` and `lat` are answered by the side,
  not read from a shared page.
- "No memory allocation while running" is not met or checked: a side allocates for
  each line, and the hub's path was not measured.
- `--spin`, on a side or on `serve`, never sleeps and takes a core (decision 5 names
  the choice). The default stays 200 µs.
- The tool server stays although its target is missed or unsettled: an agent without a
  shell can use it, and starting a program for each call costs more (2.8 ms at the
  median here) than the whole of its way.
- Exit status 4: not known whether a line was sent.
- The hub reads typed input only once another agent is there, as tailcat does.
- The tool server's `recv` and `ask` wait 45 s if no time is given.
- The `code` phrasebook's contents were chosen while building it. A second one, `ops`,
  for machines and services, builds on it: a claim there has another phrase for when it
  was not checked.
- Two paths: every sealed packet goes on both, and WireGuard's own counter drops the
  second copy. A probe every half second on each path alone finds a silent one.
- Gear 3 leaves routing and ARP to the kernel: the ordinary socket stays open, teaches
  the next hop's address, and takes over when the fast way is silent for 2 s. It always copies: with zero copy a
  stopped side could stop the card's whole queue, for other programs too.
- Added to the decisions' risks: on one machine any process of the same user can take
  a name over.

### Targets

Measured on one machine under WSL2 at a load of 1 to 3 on 10 CPUs. Here one sleeping
wake-up alone takes 26 to 32 µs. Busier, the same measurements were 2 to 10 times worse.

| Target | Default | With `--spin` |
| --- | --- | --- |
| Sleeping reader through the sequencer, under 50 µs | 70 to 78 µs, missed | 29 to 35 µs (hub spinning), met |
| Burst, reader spinning, under 1 µs a line | 0.3 µs in bursts of 64, 0.9 µs one at a time, met | the same |
| Tool server, `send` to `recv`, under 200 µs | 520 µs, missed | not established, see below |
| Cargo of 1 MB, under 10 ms | 4 to 5 ms, met | not measured |
| Gear 2 adds under 50 µs (virtual network, not a LAN) | about 170 µs to a round trip, missed | not shown |

Gear 2 is a line's round trip beside a bare UDP echo in the same containers. At a load
of 1: 279 against 110 µs by default. Spinning read 172 µs once, beside an echo of 161 µs
taken while the spinning sides still ran. Taken in turn, at loads of 3 to 14, the echo
read 149 to 404 µs and spinning 475 to 557 µs: too noisy to show anything.

What was changed for the numbers: `--spin`; a waiting agent is answered before the
line is printed; `alien bench` sends a real burst (before, it sent one line at a time).

**The tool server is not settled.** The 520 µs and a spinning 282 µs were taken with a
Python client, whose own cost is a large part of them. A compiled client
(`alien-measure/tool.py`) was run only on a loaded machine. Its medians: by default
566 to 1157 µs; with `--spin` and a sleeping client 221, 262 and 511 µs; with a
spinning client 162, 187 and 227 µs (loads 10 to 20). At a load of 25 spinning took
18 to 28 ms, against 1 to 2 ms sleeping. Whether it misses needs a quiet
machine; nothing depends on it any more. The program's own stages add to about 17 µs; the rest is crossing
between processes.

### Trials

Three agents with only the documents, the task of the last trial plus a 70-line log
that the master had to get byte for byte. One run each, all with the right answer.
Characters are those of tool calls and of their results, manuals left out.

| Run | Lines sent | Lines refused | Tool calls | Written | Read back |
| --- | --- | --- | --- | --- | --- |
| tailcat, no checker | 18 | | 37 | 10,411 | 36,976 |
| phase 1: checker over tailcat, signs | 14 | 0 | 42 | 6,880 | 22,831 |
| phase 1: checker over tailcat, words | 15 | 0 | 43 | 7,095 | 34,240 |
| alien, first | 9 | | 39 | 10,144 | 25,097 |
| alien, after fixes | 8 | | 31 | 7,866 | 16,934 |

**Phase 1.** The checker was a script outside the repository that checks a line and
types it into the tailcat channel, with a blocking `recv`. Signs and words did equally
well: no line refused in either, and much the same lines and writing. So decision 2
stands. With the language they sent fewer lines, 14 and 15 against 18. Characters and
tool calls are not comparable: the checker arms were handed commands to start, send
and receive. Both arms also saw a leftover line from a dry run, and the bridge printed
its own group rules, which word the verbs differently.

**Work clock.** The second alien run beat tailcat on characters and on turns; the
first, which lost time to a fault it found (the command a side printed did not work),
beat it on characters only. One run of each is a hint, not a result.

A further run, on another task (two jobs offered to two workers, a fact for a late
joiner, a phrase to make up), on the alien channel only: no job was done twice, the
late joiner read the pin, and the coined phrase expanded at the reader. It found README
faults, among them a phrase list that did not match the program; they are fixed. One
code was refused (`:lc:`). The report "tests passed" came from a script that only
printed it, and the phrase carried it on as fact until the master asked: no phrase
checks anything.

### Review

A separate agent reviewed the code and found 14 faults, among them a held line shown
as `(DIRECTIVE)` from the wrong sender, and a name takeover that ended both sides. All
the tests had passed before it. Thirteen were fixed at once and the
fourteenth, a cancelled call of the tool server, later. This was not the review by somebody
else, nor an audit.

A second agent reviewed two paths, gear 3, `ops` and cancelled calls. Nine findings, all
fixed: among them lines answered to a call that had just been cancelled, zero copy (now
off), and false notices about a path. A new test found that the network thread kept the
rights given for `--xdp`; no thread does now.
