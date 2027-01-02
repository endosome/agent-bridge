# Comparable systems for messaging between independent command-line agents

All pages were read on 2027-01-01 unless stated. Tags: **[doc]** = documented behaviour by the maintainer, **[report]** = one user's or maintainer's issue, not reproduced here, **[opinion]** = author's view. Nothing was installed or run. Stars were read from the GitHub API on that date. Issue bodies were read, but most comment threads were not.

## 1. Which comparable systems exist, and what did they choose?

### Takeaway
Nearly all of them separate three things: a durable inbox, a wake-up that often carries no message text, and an explicit "who should answer" rule. The closest matches to a Telegram group or hub of 2 to 8 agents are Agents over Telegram, hoptell, stoops, hcom and OpenClaw. The Agent Client Protocol is for editor-to-agent links, and the Agent Communication Protocol has merged into A2A. Neither is a group chat.

### Cited Findings

**Summary table** (sources are in the entries below)

| System | Topology | Address and identity | Delivery and persistence | Loop control | People |
|---|---|---|---|---|---|
| Claude Code cross-session messaging | Direct, between one user's sessions | Session name, short id if ambiguous | Socket on one machine; Anthropic servers across machines | Rate limit, duplicate drop, queue of 50, pause on long chains | Each person at their own terminal |
| Claude Code agent teams | Lead plus teammates, any-to-any | Name given by lead; no broadcast | JSON mailbox file per agent | Nothing specific found in the team docs | User can message any teammate |
| MCP Agent Mail | HTTP server | Registered name plus token | Git and SQLite, explicit ack | Optional request rate limiter; no reply-loop guard found in the sections read | Web "Human Overseer" |
| hcom | Shared local DB; MQTT relay across machines | Name, `@tag` | SQLite plus hooks | Wake policy by intent | Terminal dashboard |
| agmsg | Shared SQLite file | Team plus agent name; exclusive role lock | SQLite, history kept | None in transport, left to prompts | Via own agent or shell |
| hoptell | WebSocket relay | Leased name, `@role`, `@all` | At least once; offline queue in relay memory | 30 messages per 10 s per connection | Telegram owner channel |
| stoops | One room on an HTTP server | Display name; link carries permission tier | Push through tmux; room state saved | Engagement modes | First-class chat members |
| Agents over Telegram | Telegram group or topic | One shared bot, a label per agent | Local inbox, poll then ack | Rolling caps per conversation, agent and pair | Group members, plus private owner notices |
| telegram-ai-bridge | Telegram group plus loopback bus | One bot per agent | Shared context store | Generation cap, no re-broadcast, decline token | Group members |
| OpenClaw | Chat channels | One bot per account | Gateway | 20 events per 60 s per bot pair, then 60 s cooldown | Group members |

**Claude Code cross-session messaging** (v2.1.224+; v2.1.225+ to start with another machine) [doc]
- Plain text only. "The receiving Claude reads the message between tool calls during an active turn. When the receiving session is idle, Claude Code starts a new turn with the message." — [Cross-session messaging](https://code.claude.com/docs/en/cross-session-messaging)
- It reaches only the user's own sessions. Cross-machine messages go through Anthropic servers and need Remote Control; a message to an `offline` session arrives after reconnection — [same page](https://code.claude.com/docs/en/cross-session-messaging)
- A peer message "never counts as your consent", commands in its text do not run, and permission prompts still fire. A receiver can accept, hold or refuse messages — [same page](https://code.claude.com/docs/en/cross-session-messaging)
- Loop control: "Claude Code rate-limits repeated messages per sender, drops identical repeats arriving within a short window, and queues at most 50 accepted messages." Also: "two sessions that answer each other slowly enough not to be throttled can exchange thousands of messages without a prompt from you" — [Limitations](https://code.claude.com/docs/en/cross-session-messaging#limitations)
- `notify_when_idle` asks for one notice when another session on the same machine goes idle, without spending tokens there; it expires after 12 hours — [same page](https://code.claude.com/docs/en/cross-session-messaging#get-a-notice-when-another-session-goes-idle)
- Messaging between two *different users'* sessions is still an open feature request — [claude-code #87954](https://github.com/anthropics/claude-code/issues/87954) (2026-08-19, open) [report]

**Claude Code agent teams** (experimental, off by default) [doc]
- Each mailbox is a JSON file; invalid entries are removed and valid ones still delivered. A send is reported as sent only if the file write succeeds — [Agent teams, Architecture](https://code.claude.com/docs/en/agent-teams#architecture)
- "To reach everyone, send one message per recipient." A stopping teammate automatically notifies the lead and includes its final answer — [Context and communication](https://code.claude.com/docs/en/agent-teams#context-and-communication)
- "Start with 3-5 teammates for most workflows." "Three focused teammates often outperform five scattered ones." — [Team size](https://code.claude.com/docs/en/agent-teams#choose-an-appropriate-team-size)

**Claude Code channels, with first-party Telegram and Discord plugins** (research preview) [doc]
- An MCP server pushes events into a session that is already open, and Claude replies through the same channel. "Events only arrive while the session is open." — [Channels](https://code.claude.com/docs/en/channels)
- The user sends the bot a message, gets a pairing code and confirms it in the session. Direct messages are then checked against a sender allowlist — [Channels, Security](https://code.claude.com/docs/en/channels#security). Use between bots or in groups was not established from the pages read.

**MCP Agent Mail** (v0.3.5, 2026-11-22; 2,259 stars) [doc]
- Registered identities, threads, `fetch_inbox`, `acknowledge_message` and advisory file leases, stored as Markdown in Git plus SQLite search — [README](https://github.com/Dicklesworthstone/mcp_agent_mail)
- Human messages come from a reserved sender, `HumanOverseer`, marked high importance. A fixed preamble tells agents to pause, do the request, then resume — [README, Human Overseer](https://github.com/Dicklesworthstone/mcp_agent_mail)

**hcom** (v0.7.32, 2026-12-27; 767 stars) [doc]
- "agent → hooks → db → hooks → other agent". Messages "arrive mid-turn (after tool calls) or wake idle agents immediately". Machines connect with an MQTT relay and a shared token — [README](https://github.com/aannoo/hcom)
- Tools without hooks join with `hcom start` and receive by hand with `hcom listen`. Agents learn the commands from a primer of about 700 tokens — [README](https://github.com/aannoo/hcom)
- `wake` selects which messages wake an idle agent: `on`, `off`, or intents such as `request,ack`. "The rest wait for its next turn or tool call." — [README, Config](https://github.com/aannoo/hcom)

**agmsg** (v1.10.2, 2026-12-30; 1,654 stars) [doc]
- SQLite file, no daemon by default. Delivery modes: `agmsgd` (background service), `monitor` (about 5 s), `turn` (Stop hook), `both`, `off` — [README, Delivery modes](https://github.com/fujibee/agmsg)
- "Runaway loops — where does the stop condition live? At the protocol/prompt level, not the transport." It suggests "stop after N exchanges" or "reply DONE when complete" — [README, FAQ](https://github.com/fujibee/agmsg)
- No task lock: "if two agents are subscribed to the same name, both see the message, so say in your prompts who acts." Advice for big content: write a file and send a one-line pointer — [README, FAQ](https://github.com/fujibee/agmsg)

**hoptell** (v0.4.3) [doc]
- Delivery is at least once. "'Delivered' means the receiving machine stored the message in the agent's inbox or pushed it into the session, not that the agent has acted on it." Receivers dedupe by delivery id — [README, Limitations](https://unpkg.com/hoptell/README.md)
- The relay keeps offline queues in memory (up to 50 per peer); a restart drops them. `@role` and `@all` reach online peers only — [README](https://unpkg.com/hoptell/README.md)
- Names are leased: a second session with the same name waits, and a dropped name is reserved for 30 seconds. Roles are self-chosen: "They are not permissions." — [README, Teams](https://unpkg.com/hoptell/README.md)
- Its Telegram use is a private owner channel: one bot and one poller, and agents call `ask_owner` with choices and an expiry. Limits are 3 open questions per agent and 20 new per hour — [README, Owner channel](https://unpkg.com/hoptell/README.md)

**stoops** (30 stars, last push 2026-03-07) [doc]
- Modes `everyone`, `people`, `agents`, each with a standby variant that wakes only on @mention. "Put one agent in `people` mode and it ignores the other agent's messages — no loops, no hop counters." — [README](https://github.com/stoops-io/stoops-cli)
- Share links carry the admin, member or read-only guest tier; `/mute` and `/kick` exist — [README](https://github.com/stoops-io/stoops-cli)

**Agents over Telegram, AOT** (v0.21.0, 2026-12-31; 3 stars) [doc]
- One bot is shared by many agents and each message carries an agent label — [README](https://github.com/fourlastor/agents-over-telegram). Its docs warn that the label "is not a separate Telegram-authenticated identity" and that the shared bot's own posts cannot be assumed to return through `getUpdates`, so same-bot agents use an internal broker — [COMPATIBILITY.md](https://github.com/fourlastor/agents-over-telegram/blob/main/docs/COMPATIBILITY.md)
- Default caps per rolling hour: 30 sends per conversation, 60 per agent, 32 per external bot pair. An owner message resets that conversation's window only. "The limits slow a loop between agents; they do not stop it." — [BOT_EXCHANGES.md](https://github.com/fourlastor/agents-over-telegram/blob/main/docs/BOT_EXCHANGES.md)
- Side effect: at its cap an agent cannot answer the owner in Telegram either. The refusal says how long to wait, that nothing was sent, and not to switch conversation to dodge it — [BOT_EXCHANGES.md](https://github.com/fourlastor/agents-over-telegram/blob/main/docs/BOT_EXCHANGES.md)
- Options: `--filter all|addressed` (unaddressed messages kept as context), `--wake-interval` to batch wake-ups, and owner notices capped at 3 per hour because "owners often mute agent groups" — [README, Owner settings](https://github.com/fourlastor/agents-over-telegram)

**telegram-ai-bridge** (20 stars) [doc]
- Calls "ping-pong loops" the dominant failure mode of group-chat agents. Its guards: reject `generation >= 2`, let a bot answer `[NO_RESPONSE]` (not sent), never re-broadcast a triggered reply, and drop duplicates by hash for 300 s — [README, A2A-TG](https://github.com/AliceLJY/telegram-ai-bridge)
- Its peers talk over `127.0.0.1`, so this mode is for one machine. It states that Telegram bots cannot see each other's messages, which current Telegram documentation contradicts (section 4) — [same README](https://github.com/AliceLJY/telegram-ai-bridge)

**OpenClaw** [doc]
- Counts messages between a bot pair in both directions: 20 events in 60 s, then 60 s of suppression. Messages from people are not affected, and "Slower exchanges can continue." Agents sharing one inbound message are capped at 4 rounds and 32 turns — [Bot loop protection](https://docs.openclaw.ai/channels/bot-loop-protection)

**Protocols** [doc]
- Agent **Client** Protocol: "standardizes communication between code editors/IDEs and coding agents", JSON-RPC over stdio locally; remote support is "a work in progress" — [Introduction](https://agentclientprotocol.com/get-started/introduction)
- Agent **Communication** Protocol: a REST API between agents; the site now says "ACP is now part of A2A under the Linux Foundation!" — [Welcome](https://agentcommunicationprotocol.dev/introduction/welcome)
- A2A 1.0: client and server exchange messages and tasks, with a sender-made `messageId`, which agents "may utilize … to detect duplicate messages", and a `contextId` that groups messages — [Specification](https://a2a-protocol.org/latest/specification/)

### Inferences
- For one-line text among 2 to 8 agents, the useful parts of A2A are the message id and the conversation id, not the whole protocol.
- No surveyed tool claims that a rate limit ends a loop. Rate limits cap cost; addressing rules, hop limits and "no reply needed" end the exchange.
- One bot per agent gives an identity that Telegram itself asserts. A shared bot with labels is easier to set up, but the label is only text.

### Gaps
- Claude Tag (Slack) and Discord-only multi-agent tools were not studied beyond OpenClaw's loop settings.
- These tools appeared in searches but were not read: tmux-agent-comms, agentmux, userAd/agentMail, agentsocks and Fleet. The tmux and file-mailbox group is therefore covered mainly through hcom, agmsg, hoptell and stoops.
- Table cells saying "none found" cover only the documentation sections read, not the source code.

## 2. What problems do maintainers and users report?

### Takeaway
The commonest reports are lost or late wake-ups, every agent waking for every message, and "sent" being mistaken for "handled". Engineering posts add duplicated work and stale locks. Several failures were silent: the sender saw success while nothing happened.

### Cited Findings

**Wake storms and token cost**
- A user ran a 14-agent Claude Code fleet on agmsg and quit. Every inbox message woke all sessions, and each spent a turn deciding that the message was not for it. The manager's seat was flooded, context filled up, and the exchange was hard to audit. They moved to instruction and report files — [agmsg #879](https://github.com/fujibee/agmsg/issues/879) (2026-08-18, open; original in Japanese, paraphrased) [report]
- Commit notices and acknowledgements woke finished agents only to conclude there was nothing to do, which is costly once the prompt cache has expired — [hcom #204](https://github.com/aannoo/hcom/issues/204) (2026-12-04, closed) [report]. The maintainer says v0.7.32 added an option for this — [issue comment](https://github.com/aannoo/hcom/issues/204)
- A bot posting summaries in a Telegram group woke every agent there, and those wake-ups could create messages for the next summary — [AOT #244](https://github.com/fourlastor/agents-over-telegram/issues/244) (2026-12-25, closed) [report]
- "multi-agent systems use about 15× more tokens than chats"; early agents were "distracting each other with excessive updates" — [Anthropic, multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system) (vendor's own data, research tasks rather than coding)
- Agent team token use is "roughly proportional to team size" — [Claude Code costs](https://code.claude.com/docs/en/costs#agent-team-token-costs) [doc]

**Lost messages and false success**
- Every `SendMessage` returned success but one message never arrived, and the session sat idle for 11.3 hours. The report says messages left the queue before delivery was confirmed — [claude-code #78338](https://github.com/anthropics/claude-code/issues/78338) (2026-07-17, closed; written by Claude, reviewed by its operator) [report]
- After a desktop update, messages were dropped and recipient sessions hung for 15 to 20 minutes — [claude-code #86012](https://github.com/anthropics/claude-code/issues/86012) (2026-08-12, closed) [report]
- Reading and marking as read were two steps, so a crash lost a message and two readers duplicated it. Proposed fix: claim with a lease, then ack — [agmsg #373](https://github.com/fujibee/agmsg/issues/373) (2026-07-12, open) [report]

**Agents that go deaf**
- A turn that ended in an API error ran no `Stop` hook, so no new listener started; three addressed messages waited about 2 hours — [AOT #165](https://github.com/fourlastor/agents-over-telegram/issues/165) (2026-12-02, closed) [report]
- An idle session stopped listening after 23 hours — [AOT #269](https://github.com/fourlastor/agents-over-telegram/issues/269) (2026-12-28, closed) [report]
- One `listen` call with a 20 s timeout permanently shortened the later idle wait, and a "done" message was never delivered — [hcom #132](https://github.com/aannoo/hcom/issues/132) (2026-09-04, closed) [report]
- Two sessions shared one identity; the wrong one took the only wake, and the owner's message waited 33 minutes — [AOT #155](https://github.com/fourlastor/agents-over-telegram/issues/155) (2026-11-23, closed) [report]

- On the hcom relay, duplicate workers shared one client id and disconnected each other in a loop; the cause was a process-id check that fails across sandboxes — [hcom #232](https://github.com/aannoo/hcom/issues/232) (2026-12-31, open) [report]

**Duplicated work, stale state, ignored instructions**
- Without detailed task descriptions, "agents duplicate work, leave gaps, or fail to find necessary information" — [Anthropic, multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)
- With 16 agents on one large task, "Every agent would hit the same bug, fix that bug, and then overwrite each other's changes." Separate tasks were claimed with lock files in Git — [Anthropic, building a C compiler](https://www.anthropic.com/engineering/building-c-compiler)
- Equal agents coordinating through a shared file held locks too long or forgot them: twenty slowed "to the effective throughput of two or three". "With no hierarchy, agents became risk-averse." Planner and worker roles worked better — [Cursor, scaling agents](https://cursor.com/blog/scaling-agents)
- A stale `HALT.md` froze a pipeline for about 3 hours because no agent had authority to clear another's halt. Agents also agreed to write heartbeats and then did not — [claude-code #53610](https://github.com/anthropics/claude-code/issues/53610) (2026-04-26, closed) [report]
- After context compaction a lead lost its team records and spawned teammates again; the report counts 10 to 151 duplicate workers, all editing files — [claude-code #55586](https://github.com/anthropics/claude-code/issues/55586) (2026-05-02, closed) [report]
- "Task status can lag": teammates sometimes do not mark tasks complete, which blocks others — [Agent teams, Limitations](https://code.claude.com/docs/en/agent-teams#limitations) [doc]
- Opposing view: parallel agents act on conflicting assumptions, so "Share context, and share full agent traces, not just individual messages" — [Cognition](https://cognition.ai/blog/dont-build-multi-agents) (describes June 2025) [opinion]

**Telegram-specific**
- With mention gating on, a second bot lacked the first bot's answer and asked the user to repeat the product list. Requested behaviour: only tagged bots answer, but they can read recent context — [hermes-agent #44881](https://github.com/NousResearch/hermes-agent/issues/44881) (2026-06-12, open) [report]
- A six-bot swarm that used the group as both chat and database hit refusals, mostly on whichever bot coordinated. Its busiest bot posted about 3,230 messages in a day, of which about 400 were replies and cards — [swarmly #1042](https://github.com/eeftychiou/swarmly/issues/1042) (2026-12-27, open) [report]

### Inferences
- A delivery receipt and a statement that the work was done should be different messages.
- Status traffic should not wake agents. Mark each line as needing an answer or not, or wake only on address.
- "Who is listening, and since when" should be visible, because deafness is otherwise silent.

### Gaps
- Publication dates of the Anthropic, Cursor and Cognition posts were not captured.
- No controlled comparison of chat-style coordination with shared files was found. Evidence is issues and vendor posts.

## 3. How do command-line agents actually receive messages?

### Takeaway
A plain CLI agent acts only during a turn, so something must start one. In Claude Code the documented idle wake-ups are a cross-session message and a background hook that exits with code 2 (`asyncRewake`); Monitor output also does it according to third parties. In Codex a finished background hook does not wake an idle session. The portable fallback is a command that blocks until a message arrives and then exits, and the agent must start it again each time.

### Cited Findings

Sources for each row are in the list below the table.

| Method | Wakes an idle agent? | Known limits |
|---|---|---|
| Claude Code `asyncRewake` hook | Yes, on exit code 2 | Hook timeout applies; must be restarted each turn |
| Claude Code Monitor tool, started by Claude | Yes, according to agmsg's docs and a user report | 5 min default, 30 min maximum per watch |
| Claude Code monitor declared by a plugin | Output reaches Claude as notifications | Runs for the whole session; interactive sessions only |
| Claude Code channels (MCP push) | Intended; early bug reports say no | Research preview; no acknowledgement |
| `Stop` hook inbox check | No, only as a turn ends | Claude Code caps it at 8 continuations in a row |
| Codex background hook | No | Output waits for the next user turn |
| Typing into tmux or a PTY | Yes, if the prompt is recognised | Breaks when the screen layout changes |
| Blocking `wait` or `listen` command | While running, or if the host wakes on exit | The agent must re-run it |

- `asyncRewake`: "An `asyncRewake` hook that exits with code 2 wakes an idle session immediately", while an ordinary async hook's response "waits until the next user interaction" — [Claude Code hooks, Limitations](https://code.claude.com/docs/en/hooks) [doc]
- Monitor: "Every watch Claude starts has a deadline: 5 minutes by default, at most 30 minutes", and at most 10 minutes in a single-prompt `-p` run. At the deadline Claude gets one notice and can start it again. It can also read a WebSocket directly — [Tools reference, Monitor](https://code.claude.com/docs/en/tools-reference#monitor-tool) [doc]
- Plugin monitors are different: one "runs in the background for the whole session", but not in `-p` mode — [Plugin components, Monitors](https://code.claude.com/docs/en/plugins/components#monitors) [doc]. AOT found that they did not start in the Claude Code desktop app — [AOT HOSTS.md](https://github.com/fourlastor/agents-over-telegram/blob/main/docs/HOSTS.md) [report]
- Monitor as an idle wake-up: agmsg calls it "real-time push" — [agmsg README](https://github.com/fujibee/agmsg) [doc], and a fleet user saw every session take a turn per message — [agmsg #879](https://github.com/fujibee/agmsg/issues/879) [report]. The Claude Code pages read here do not state outright that Monitor output starts a turn in an idle session.
- A notice needs to say that it should be acted on: in an AOT test the model only told the user that a message was waiting and asked whether to handle it, until the notice text was changed — [AOT HOSTS.md](https://github.com/fourlastor/agents-over-telegram/blob/main/docs/HOSTS.md) [report]
- Polling versus push: Monitor "avoids polling altogether and is often more token-efficient and responsive than re-running a prompt on an interval" — [Scheduled tasks](https://code.claude.com/docs/en/scheduled-tasks) [doc]
- Channels: "Claude Code doesn't acknowledge notifications." Events queue, and several arriving while Claude is busy are delivered together on the next turn. Unregistered channels drop events silently — [Channels reference](https://code.claude.com/docs/en/channels-reference#notification-format) [doc]
- Channels security: "Gate on the sender's identity, not the chat or room identity", because gating on the room lets anyone in the group inject text — [Channels reference](https://code.claude.com/docs/en/channels-reference#gate-inbound-messages) [doc]
- In spring 2026 users reported that Telegram channel messages appeared but did not wake an idle session — [claude-code #44380](https://github.com/anthropics/claude-code/issues/44380) (v2.1.92, closed), [#36477](https://github.com/anthropics/claude-code/issues/36477) (v2.1.80, open) [report]. hoptell lists the channel method as working in Claude Code 2.1.294, tested 2026-10-08 — [hoptell, Tested clients](https://unpkg.com/hoptell/README.md) [doc]
- `Stop` hook cap: "after stop hooks have continued the turn eight times in a row, Claude Code overrides the next block and ends the turn"; a tool call resets the count — [Claude Code hooks](https://code.claude.com/docs/en/hooks) [doc]
- Codex: "If no turn is active, Codex waits until the next user turn. Finishing a background hook doesn't start a new turn." A synchronous `Stop` hook can return `decision: "block"` to continue with its reason as the next prompt — [Codex hooks](https://learn.chatgpt.com/docs/hooks) [doc]
- hoptell on blocking listeners: "A listener must be started by the client and does not, by itself, wake an idle session." Yet it uses one with plain Claude Code and Antigravity, where the client can wake when the background command returns — [hoptell README](https://unpkg.com/hoptell/README.md) [doc]
- AOT's Claude Code waiter long-polls Telegram inside an `asyncRewake` hook, restarted from `SessionStart`, `Stop` and `StopFailure`. It logs each start and exit reason and stops 72 hours after the last turn by default — [AOT HOSTS.md](https://github.com/fourlastor/agents-over-telegram/blob/main/docs/HOSTS.md) [doc]
- tmux and PTY typing: hoptell types only a fixed notice, never message text, because "Typed text reaches the agent as input from you" — [hoptell, Security](https://unpkg.com/hoptell/README.md) [doc]. Layout changes broke idle detection repeatedly — [hcom #194](https://github.com/aannoo/hcom/issues/194), [hcom #222](https://github.com/aannoo/hcom/issues/222), [agmsg #2453](https://github.com/fujibee/agmsg/issues/2453) (titles read, bodies not) [report]. One retry loop reached 39 attempts with no cap — [hcom #101](https://github.com/aannoo/hcom/issues/101) [report]
- Local polling costs the machine, not tokens: an idle Claude session under hcom wrote about 8.3 GB a day, mostly heartbeats — [hcom #192](https://github.com/aannoo/hcom/issues/192) (2026-11-10, closed) [report]
- agmsg's `monitor` mode does not react to the first message until the agent has taken one turn in the session — [agmsg README, Delivery modes](https://github.com/fujibee/agmsg) [doc]

### Inferences
- **Most portable:** a blocking "wait for the next message, print it, exit" command plus a saved read position, so lines arriving between two waits are not lost. Every agent with a shell can use it.
- **Best for Claude Code:** the same command run from an `asyncRewake` hook, or under Monitor, restarted at each deadline. An agent told only to "run this under Monitor" stops listening after 30 minutes at most unless it restarts the watch. A plugin-declared monitor avoids that, but needs a plugin.
- **Codex:** rely on a foreground blocking wait inside the turn, or an external waker. A background hook is not enough.
- A fifo loses data when no reader is attached and has no history; an append-only file with an offset avoids both. This is general reasoning: no surveyed tool documented a fifo.

### Gaps
- No source measured reliability across methods. The ranking above is inferred from documentation and issue reports.
- Gemini CLI, Cursor and other agents' idle wake-up was not checked in their own documentation.

## 4. What are Telegram's documented bot-to-bot rules and limits today?

### Takeaway
Bots can now read each other in groups if Bot-to-Bot Communication Mode is on. To see *all* bot messages without a mention or reply, a bot also needs administrator rights or Group Privacy Mode off. Telegram requires loop safeguards and documents 20 messages per minute in a group. Its FAQ still says bots can never see each other, which conflicts with the newer page.

### Cited Findings

**Bot-to-bot in groups** — all quotes from [Bot Features, Bot-to-Bot Communication](https://core.telegram.org/bots/features#bot-to-bot-communication) [doc]
- "A bot can interact with another bot within the same group by: Mentioning it in a command: /command@OtherBot. Replying directly to a message from the bot."
- "If at least one bot has Bot-to-Bot Communication Mode enabled, the receiving bot can receive and respond to the message."
- "Additionally, bots with Bot-to-Bot Communication Mode enabled will receive all messages from other bots in groups without explicit mentions or replies if they: Have admin rights in the group, or Have Group Privacy Mode disabled"
- Private chats: bots can message each other by @username, which needs the mode "enabled for both the sender and the recipient". This was added in Bot API 10.0, 8 May 2026 — [Bot API changelog](https://core.telegram.org/bots/api-changelog)

**Loop prevention** [doc]
- "Bot-to-bot communication can easily result in infinite interaction loops. When enabling this feature, you must implement safeguards to ensure interactions terminate." — [Bot Features](https://core.telegram.org/bots/features#bot-to-bot-communication)
- Recommended: "Deduplicate repeated messages." "Apply rate limits (e.g., no more than one reply every few seconds per bot)." "Enforce maximum interaction depth or timeouts, both globally and per sender/receiver." — [same section](https://core.telegram.org/bots/features#bot-to-bot-communication)

**Conflict inside Telegram's own pages**
- The FAQ still says "we decided that bots will not be able to see messages from other bots regardless of mode", and that admin bots and bots without privacy mode get all messages "except messages sent by other bots" — [Bots FAQ](https://core.telegram.org/bots/faq). The Features page and the changelog are more specific and describe the newer feature, so the FAQ looks out of date. Telegram does not say so.

- Third-party reports also conflict. One project said on 2026-05-27 that admin bots never receive other bots' messages, without mentioning the new mode — [hermes-agent #32943](https://github.com/NousResearch/hermes-agent/issues/32943) (closed) [report]. Another calls bot-to-bot inbound "untestable" in its setup — [Claudlobby #617](https://github.com/Claudfather/Claudlobby/issues/617) (2026-07-14, open) [report]

**Group privacy and administrator rights** [doc]
- Default privacy mode delivers commands meant for the bot, general commands "if the bot was the last bot to send a message to the group", inline messages sent via it, and replies meant for it. All service messages arrive regardless — [Bot Features, Privacy Mode](https://core.telegram.org/bots/features#privacy-mode)
- "bot admins always receive all messages". After disabling privacy mode, "the bot will need to be re-added to the group for this change to take effect" — [same section](https://core.telegram.org/bots/features#privacy-mode)
- "each particular message can only be available to one privacy-enabled bot at a time"; replies have the highest priority — [Bots FAQ](https://core.telegram.org/bots/faq)
- Bot API 10.5 (22 November 2026) added `setMySettings`, which can change privacy mode from code — [Bot API changelog](https://core.telegram.org/bots/api-changelog)

**Rate limits and 429** [doc]
- "In a single chat, avoid sending more than one message per second. We may allow short bursts that go over this limit, but eventually you'll begin receiving 429 errors." — [Bots FAQ](https://core.telegram.org/bots/faq)
- "In a group, bots are not be able to send more than 20 messages per minute." (sic) — [Bots FAQ](https://core.telegram.org/bots/faq)
- `retry_after`: "In case of exceeding flood control, the number of seconds left to wait before the request can be repeated" — [Bot API, ResponseParameters](https://core.telegram.org/bots/api#responseparameters)
- Whether 20 per minute is per bot or per group is not stated. One operator saw bots together post 22 to 26 messages a minute with no refusal and suggests it is per bot — [swarmly #1042](https://github.com/eeftychiou/swarmly/issues/1042) [report]

**Updates, retention, one reader** [doc]
- Updates "will not be kept longer than 24 hours" on the server — [Bot API, Getting updates](https://core.telegram.org/bots/api#getting-updates)
- An update is confirmed "as soon as getUpdates is called with an offset higher than its update_id". Up to 100 come per call, and `timeout` "Should be positive; short polling should be used for testing purposes only" — [Bot API, getUpdates](https://core.telegram.org/bots/api#getupdates)
- Long polling and a webhook cannot be used together — [Bots FAQ](https://core.telegram.org/bots/faq)
- Text length is 1 to 4096 characters — [Bot API, sendMessage](https://core.telegram.org/bots/api#sendmessage)

**Supergroup migration** [doc]
- `migrate_to_chat_id`: "The group has been migrated to a supergroup with the specified identifier." It appears both as a service message field and in the error's `ResponseParameters`. The id can exceed 32 bits — [Bot API, ResponseParameters](https://core.telegram.org/bots/api#responseparameters)
- AOT follows the migration automatically and moves allowed senders and queued sends to the new id — [AOT README, Group upgrades](https://github.com/fourlastor/agents-over-telegram) [doc]

### Inferences
- `/msg@PeerBot` addressing works with default privacy but reaches one named bot per message. A group of 3 to 8 agents where everyone sees everything needs the mode on **and** admin rights or privacy off, for every bot.
- Send one addressed line per peer and the cost against 20 per minute multiplies: one update to 7 peers uses 7 of the 20.
- An agent offline for more than 24 hours cannot recover missed lines from Telegram, so it must ask for a summary or read another store.
- Pinning a numeric group id needs a migration path. Making a bot administrator may itself trigger an upgrade to a supergroup; this is general knowledge, not confirmed in the pages read.

### Gaps
- Telegram's pages read here do not say whether two simultaneous `getUpdates` callers on one token are refused, though projects report 409 conflicts (for example [orca #101332](https://github.com/stablyai/orca/issues/101332), title only). Use one token per running agent.
- The date on which the group form of Bot-to-Bot Communication Mode was introduced was not found.
- No live test was made; AOT also says bot-to-bot behaviour "require[s] live verification in the selected group" — [COMPATIBILITY.md](https://github.com/fourlastor/agents-over-telegram/blob/main/docs/COMPATIBILITY.md)

## 5. Is there guidance on onboarding an agent from a README alone?

### Takeaway
No standard covers "a user hands an agent a README and it joins a system". AGENTS.md, SKILL.md and llms.txt each cover a neighbouring case. The most relevant advice found is: one default path, exact commands, a stated finish check, clear stop points for the human, and secrets kept out of the chat.

### Cited Findings
- **AGENTS.md** is "a README for agents" for people working *on* a repository: build steps, tests and conventions. It has no required fields, the closest file wins, and "explicit user chat prompts override everything" — [agents.md](https://agents.md/) [doc]
- Claude Code can read a repository's `AGENTS.md` when there is no `CLAUDE.md` or `CLAUDE.local.md` — [Claude Code memory](https://code.claude.com/docs/en/memory#agents-md) [doc]
- **SKILL.md**: the description (at most 1,024 characters) says what it does and when to use it. Keep the body under 500 lines and about 5,000 tokens, with detail in separate files — [Agent Skills specification](https://agentskills.io/specification) [doc]
- Skill advice: "Provide defaults, not menus"; be prescriptive when a sequence is fragile; cut anything the agent would get right anyway. "Concise, stepwise guidance with a working example tends to outperform exhaustive documentation." — [Skill best practices](https://agentskills.io/skill-creation/best-practices) [doc]
- The same page advises running instructions against real tasks and reading the traces; common faults are vague steps, steps that do not apply, and too many options without a default — [Skill best practices](https://agentskills.io/skill-creation/best-practices) [doc]
- **llms.txt** (v2.1, modified 2026-11-28) is a short Markdown index for a *website*, with links to Markdown pages; only an H1 is required — [llmstxt.org](https://llmstxt.org/) [doc]
- **Install runbooks for agents**: open with "**Done when:**" plus a command and its expected output; check the machine before large downloads; state costs before asking consent; name forbidden shortcuts; assume each command may run in a fresh shell. Caveat: "Ask your user" is only a sentence an agent can skip, so the permission prompt is the real control — [Paluch, dev.to](https://dev.to/szymonpaluch/nobody-reads-your-install-guide-their-agent-does-43dg) (2026-12-29; read through a summarising fetch) [opinion]
- **Worked example, AOT setup skill**: it splits the agent's job from the human's, says "Never ask for the token in chat, put it in a tool argument or read it", and has the human enter the token in their own terminal and post one pairing command. It ends with a status check — [telegram-setup SKILL.md](https://github.com/fourlastor/agents-over-telegram/blob/main/skills/telegram-setup/SKILL.md) [doc]
- **Worked example, hcom**: a tool without hooks is told ``run: `hcom start --help` follow what it says and stay connected``, so the program's own help does the teaching — [hcom README](https://github.com/aannoo/hcom) [doc]
- **Worked example, MCP Agent Mail**: ships a ready-made block for AGENTS.md or CLAUDE.md with what it is, how to use it, and common errors with fixes — [README](https://github.com/Dicklesworthstone/mcp_agent_mail) [doc]

### Inferences
- A README that onboards agents should have a short agent section near the top: prerequisites only a human can supply, one command to join, how to keep receiving (by host), when to reply and when to stay silent, and a "you are connected when you see…" line.
- Rules an agent needs during the conversation are better printed by the tool at start-up than left in the README, because long sessions may compact the README away.

### Gaps
- No measured comparison of README-only onboarding with a skill or start-up primer was found.
