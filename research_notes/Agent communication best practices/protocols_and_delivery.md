# Agent communication protocols and message delivery semantics

*All sources fetched 2027-01-01 unless noted. "Spec" = specified behaviour. "Opinion" = practitioner advice. Target system for the "worth it?" judgements: 2 to 8 agents, one-line text, chat group or hub relay, no server-side storage. Those judgements are this researcher's and appear only under Inferences.*

## 1. What do the agent protocols specify, and what is their status?

### Takeaway
A2A (v1.x, now under the Agentic AI Foundation) and MCP (2026-07-28) are the active mainstream standards. Both are client-to-server: neither defines "one agent versus everyone in the room" addressing or a generic in-reply-to-message field. ACP (IBM/BeeAI) has merged into A2A and its repository is archived. The designs closest to a multi-agent chat room are ANP Messaging, SLIM and the old FIPA-ACL/KQML, and the fields they share are a small set: sender, receiver(s), message id, reply-to id, and optionally a message type.

### Cited Findings

**Status table**

| Protocol | Status at 2027-01-01 | Source |
|---|---|---|
| A2A | Active. v1.0.0 released 2026-03-12, v1.0.1 on 2026-05-28. Became a hosted project of the Agentic AI Foundation (announced 2026-08-17) | [A2A releases](https://github.com/a2aproject/A2A/releases); [AAIF blog](https://aaif.io/blog/a2a-joins-aaif) |
| MCP | Active. "The **current** protocol version is **2026-07-28**". Listed as an AAIF project | [MCP versioning](https://modelcontextprotocol.io/specification/versioning); [AAIF projects](https://aaif.io/projects/) |
| ACP (IBM/BeeAI) | Superseded. "ACP is now part of A2A under the Linux Foundation!"; repository archived, last push 2025-08-25 | [ACP README](https://github.com/i-am-bee/acp); [LF AI & Data post](https://lfaidata.foundation/?p=7689) |
| AGNTCY / SLIM | Active. `slim-v3.6.1` released 2026-12-21. Wire protocol is an individual Internet-Draft (-03), expires 6 May 2027, not a standard | [SLIM releases](https://github.com/agntcy/slim/releases); [draft-mpsb-agntcy-slim](https://datatracker.ietf.org/doc/draft-mpsb-agntcy-slim/) |
| ANP | Active. Specification set 1.2; repository pushed 2026-12-17. The meta-protocol (ANP-06) is still a draft | [ANP README](https://github.com/agent-network-protocol/AgentNetworkProtocol) |
| FIPA-ACL | Document status "Standard", dated 2002/12/03. No later revision found | [FIPA SC00061G](http://www.fipa.org/specs/fipa00061/SC00061G.html), read via [Wayback copy](https://web.archive.org/web/2022/http://www.fipa.org/specs/fipa00061/SC00061G.html) |
| KQML | Historical. The 1993 text is a self-declared draft that asks not to be cited as an official position | [KQML draft, 15 June 1993 (PDF)](https://research.cs.umbc.edu/kqml/papers/kqmlspec.pdf) |

- The ACP team "will be winding down active development and will begin contributing its technology and expertise directly to A2A" — [LF AI & Data post](https://lfaidata.foundation/?p=7689)
- AGNTCY was donated by Cisco to the Linux Foundation, announced 2025-07-29 (from search summary, page not opened) — [Linux Foundation press release](https://www.linuxfoundation.org/press/linux-foundation-welcomes-the-agntcy-project-to-standardize-open-multi-agent-system-infrastructure-and-break-down-ai-agent-silos)
- Version conflict, minor: the A2A specification page on `main` still names 1.0.0 as "Latest Released Version" while the release list shows v1.0.1. The delivery and idempotency sentences quoted below were checked and are present in the v1.0.1 tag — [spec at v1.0.1](https://github.com/a2aproject/A2A/blob/v1.0.1/docs/specification.md)

**Field comparison (specified behaviour)**

| | Message id | Conversation id | In reply to | Type / performative | One versus everyone |
|---|---|---|---|---|---|
| A2A | `message_id` required, set by creator | `context_id`, `task_id` optional | No message-level field; `reference_task_ids` refers to tasks | No performative; `role` is user or agent | None found: client-to-server requests |
| MCP | JSON-RPC `id` on requests | None at protocol level (sessions removed) | Response carries the request's `id` | Request / response / notification | None: client-to-server |
| SLIM | Message identifier in header | Session identifier | Not found | Session-message type | Instance name, service prefix (anycast), or group channel |
| ANP Messaging | `message_id` and `operation_id` required | `conversation_id` | `reply_to_message_id` optional | Method and content type | Direct or group; mentions of an agent, or `all` / `agents` / `humans` |
| FIPA-ACL | `reply-with` | `conversation-id` | `in-reply-to` | Performative, the only mandatory parameter | `receiver` is one name or a set |
| KQML | `:reply-with` | Not found | `:in-reply-to` | The message *is* a performative | `:receiver`, or a `broadcast` performative |

*A2A*
- "The unique identifier (e.g. UUID) of the message. This is created by the message creator." The field is REQUIRED — [a2a.proto](https://github.com/a2aproject/A2A/blob/main/specification/a2a.proto)
- A `contextId` "logically groups multiple related Task and Message objects, providing continuity across a series of interactions" — [A2A spec](https://github.com/a2aproject/A2A/blob/main/docs/specification.md)
- `Role` has only `ROLE_USER` ("from the client to the server") and `ROLE_AGENT` ("from the server to the client") — [a2a.proto](https://github.com/a2aproject/A2A/blob/main/specification/a2a.proto)
- Discovery: an Agent Card at `https://{server_domain}/.well-known/agent-card.json`. Required fields: name, description, supported interfaces, version, capabilities, default input and output modes, skills — [A2A spec](https://github.com/a2aproject/A2A/blob/main/docs/specification.md); [a2a.proto](https://github.com/a2aproject/A2A/blob/main/specification/a2a.proto)
- Versioning: "Clients MUST send the `A2A-Version` header with each request". An unsupported version MUST yield `VersionNotSupportedError` — [A2A spec §3.6](https://github.com/a2aproject/A2A/blob/main/docs/specification.md)
- The spec does say "Events MUST be broadcast to all active streams for that task". This is fan-out of one task's updates to its subscribers, not group addressing of agents — [A2A spec §3.5.2](https://github.com/a2aproject/A2A/blob/main/docs/specification.md)

*MCP (2026-07-28)*
- Made stateless: "remove the `initialize`/`notifications/initialized` handshake. Every request now carries its protocol version and client capabilities in `_meta`". Protocol-level sessions, `ping` and stream resumability were also removed — [MCP changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog)
- Any state spanning requests "**MUST** be referenced by an explicit identifier the client passes on each request" — [MCP basic](https://modelcontextprotocol.io/specification/2026-07-28/basic/index)
- Notifications are one-way: "The receiver **MUST NOT** send a response" and they "**MUST NOT** include an ID" — [MCP basic](https://modelcontextprotocol.io/specification/2026-07-28/basic/index)
- Discovery: `server/discover` returns versions, capabilities and identity. Servers MUST implement it; calling it is optional — [MCP discover](https://modelcontextprotocol.io/specification/2026-07-28/server/discover); [MCP versioning](https://modelcontextprotocol.io/specification/versioning)

*ACP (historical)*
- Concepts listed: Agent Manifest (discovery), Run, Message, MessagePart, Await, Sessions. A `role` parameter was added to Message "for better agent identification" — [ACP README](https://github.com/i-am-bee/acp)

*SLIM*
- Names have the form `organization/namespace/service/id`. The three-part prefix "addresses a service for anycast discovery. Adding the final ID addresses an instance. A group channel uses the same four-component form" — [SLIM draft §3.4](https://datatracker.ietf.org/doc/draft-mpsb-agntcy-slim/)
- "A name ID is a routing identifier, not proof of identity" — [SLIM draft §3.4](https://datatracker.ietf.org/doc/draft-mpsb-agntcy-slim/)
- In a group session, "Every message published to the channel is delivered to all current participants", and only the moderator can invite or remove — [SLIM sessions](https://slim.agntcy.org/latest/slim/architecture/sessions/)

*ANP*
- "For message-type operations, the sender **SHOULD** directly sets `operation_id = message_id`". Both "**MUST** remain unchanged when retrying" — [ANP P1 Core Binding](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/01-core-binding.md)
- Group messages get a host-assigned `group_event_seq` that "**MUST** monotonically increases within the same group" — [ANP P4](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/04-group-messaging-base-semantics.md)
- Mentions: "The character `@` and the text following it are human interface syntax only". The identity is the structured target. Roles are `addressee` (default) or `cc`, the latter "not necessarily expected to act". Group selectors are "mention targets, not authorization roles" — [ANP P9](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/09-message-mentions.md)
- Discovery at `/.well-known/agent-descriptions` — [ANP-08](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/08-ANP-Agent-Discovery-Protocol-Specification.md)
- On negotiation, ANP-06 says "the meta-protocol is not a mandatory protocol for agent collaboration; it is optional", and that "fully relying on natural-language multi-round negotiation increases latency, cost, and uncertainty" — [ANP-06 (draft)](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/06-anp-agent-communication-meta-protocol-specification.md)

*FIPA-ACL and KQML*
- FIPA: the performative is the only parameter mandatory in all messages, "although it is expected that most ACL messages will also contain sender, receiver and content parameters" — [FIPA SC00061G](https://web.archive.org/web/2022/http://www.fipa.org/specs/fipa00061/SC00061G.html)
- FIPA on multicast: "the sender intends the message for each recipient" in the set — [FIPA SC00061G §2.2.2](https://web.archive.org/web/2022/http://www.fipa.org/specs/fipa00061/SC00061G.html)
- FIPA's id recipe: uniqueness by "the concatenation of the globally unique identifier of the sender agent to an identifier (for example, a progressive number) that is unique within the scope of the sender agent itself" — [FIPA SC00061G §2.5.2](https://web.archive.org/web/2022/http://www.fipa.org/specs/fipa00061/SC00061G.html)
- FIPA `reply-by`: the latest time by which the sender would like a reply — [FIPA SC00061G §2.5.5](https://web.archive.org/web/2022/http://www.fipa.org/specs/fipa00061/SC00061G.html)
- FIPA defines 22 communicative acts, including Inform, Request, Agree, Refuse, Failure, Query If, Propose, Cancel and Not Understood. Not Understood tells the sender "that nothing has been done as a result of the message" — [FIPA SC00037J](https://web.archive.org/web/2022/http://www.fipa.org/specs/fipa00037/SC00037J.html)
- KQML: if `:reply-with` is absent or `nil`, "the sender does not expect a reply" — [KQML draft §4](https://research.cs.umbc.edu/kqml/papers/kqmlspec.pdf)
- KQML `broadcast`: route to each outgoing connection "unless the recipient has already received a broadcast performative with this :reply-with (for cycle detection)" — [KQML draft §5.10](https://research.cs.umbc.edu/kqml/papers/kqmlspec.pdf)

*Surveys (arXiv preprints; only abstracts read)*
- A 2026 analysis of 18 protocols finds mature transport, streaming and schema support but "limited protocol-level mechanisms for clarification, context alignment, and verification". As a result, "semantic responsibilities are often pushed into prompts, wrappers, or application-specific orchestration logic" — [arXiv 2604.02369v3](https://arxiv.org/abs/2604.02369)
- The most-used side-by-side of MCP, ACP, A2A and ANP dates from May 2025, before ACP merged and before A2A 1.0 and the stateless MCP, so its status claims are stale — [arXiv 2505.02279v2](https://arxiv.org/abs/2505.02279)

### Inferences

Worth it for 2 to 8 agents with one-line text:

| Idea | Verdict | Reason |
|---|---|---|
| Sender plus explicit addressee (one name or "all") | Adopt | Common to FIPA, KQML, ANP, SLIM. In a room of more than two it decides who should act |
| Distinguish "to" from "cc" | Adopt as convention | ANP's default is that only the addressee is expected to act; stops eight agents answering one line |
| Short message id, sender name plus counter (`a7`) | Adopt | FIPA's recipe. Needs no UUID and doubles as a sequence number |
| In-reply-to id | Adopt when more than one thread is open | With two agents and one topic, order is usually enough. Telegram replies give this natively |
| State whether a reply is expected | Adopt | KQML's `:reply-with` rule, and MCP's request/notification split, in one word |
| Small set of types: request, inform, done/failed, refuse, not-understood | Adopt at most 4 to 6 words, as plain text | The value is in separating "please do" from "for your information", and in saying "nothing was done" |
| Conversation id | Skip by default | One room is one context; use a task label if several tasks interleave |
| Agent card | One-line hello instead | `name, role, what I can do, version`. Well-known URLs need a web server |
| Version and capability negotiation | Put a version in the hello; refuse or warn on mismatch | Follows the stateless direction MCP took. Full negotiation is not justified |
| JSON envelopes, signed cards, DIDs, MLS | Skip | They solve cross-organisation problems. Chat platform or hub identity is the better fit here |

- Adopting A2A or MCP as the wire format would not by itself give this system group chat semantics.

### Gaps
- "ACP" is overloaded. Only IBM/BeeAI's Agent Communication Protocol was covered.
- ACP's detailed field list was not read beyond its README.
- No peer-reviewed survey was confirmed: all three surveys found are arXiv preprints.
- An Axios report on A2A's move could not be opened (HTTP 403); the AAIF post was used instead.
- SLIM version history is unclear: a search summary mentioned a "SLIM v1.0" post dated 2026-02-03, while GitHub shows 3.6.1. Likely different numbering (protocol versus implementation), not verified.
- Whether FIPA or KQML are formally withdrawn was not verified.

## 2. What do messaging systems say about lost, repeated and out-of-order messages?

### Takeaway
Without storage, the honest guarantee is at-most-once: a message reaches whoever is connected, or is lost. Certainty on both sides is impossible, so the established remedies are modest: stable ids so repeats are recognised, per-sender sequence numbers so gaps are noticed, and an application-level reply as the only real proof that something was done.

### Cited Findings

**No protocol gives certainty**
- The two generals problem shows that no exchange of messages over a lossy channel gives both sides shared certainty. The proof was first published by Akkoyunlu, Ekanadham and Huber (1975) and named by Jim Gray (1978). The pragmatic approach is to "accept the uncertainty of the communications channel and not attempt to eliminate it, but rather mitigate it to an acceptable degree" — [Wikipedia, secondary](https://en.wikipedia.org/wiki/Two_Generals%27_Problem)
- A2A: "Messages MUST NOT be considered a reliable delivery mechanism for critical information." — [A2A spec](https://github.com/a2aproject/A2A/blob/main/docs/specification.md)

**Delivery classes**
- MQTT QoS 0, at most once: "No response is sent by the receiver and no retry is performed by the sender. The message arrives at the receiver either once or not at all." QoS 1 "ensures that the message arrives at the receiver at least once" — [MQTT 5.0 §4.3](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html)
- Core NATS: "If a subscriber is not listening on the subject (no subject match), or is not active when the message is sent, the message is not received." Applications can add reliability themselves "with proven and scalable reference designs such as acks and sequence numbers" — [NATS docs](https://github.com/nats-io/nats.docs/blob/master/nats-concepts/what-is-nats/README.md)
- NATS JetStream's "exactly once" depends on a publisher-supplied unique message id, server memory of ids for a rolling period, and a double acknowledgement. It therefore needs stored state — [JetStream docs](https://github.com/nats-io/nats.docs/blob/master/nats-concepts/jetstream/README.md)
- SLIM offers acknowledged sessions with a retry limit "before a delivery failure is reported", or best effort when no limit is set — [SLIM sessions](https://slim.agntcy.org/latest/slim/architecture/sessions/)

**Repeats and idempotency**
- XEP-0198 on resending unacknowledged messages: "resending them might result in duplicates; there is no way to prevent such a result in this protocol, although use of the XMPP 'id' attribute on all stanzas can at least assist the intended recipients in weeding out duplicate stanzas" — [XEP-0198 v1.6.3](https://xmpp.org/extensions/xep-0198.html)
- Matrix: the client-generated transaction id lets the server "distinguish a new request from a retransmission of a previous request so that it can make the request idempotent" — [Matrix C-S API v1.20](https://spec.matrix.org/latest/client-server-api/)
- A2A is weaker: "Send Message operations MAY be idempotent. Agents may utilize the messageId to detect duplicate messages." Push notifications are at least once, and "Clients SHOULD process notifications idempotently, as duplicate deliveries may occur" — [A2A spec §3.3.1, §3.5.3](https://github.com/a2aproject/A2A/blob/main/docs/specification.md)
- ANP: retries keep the same id and the payload "**MUST** remain semantically equivalent". For group messages the receiver SHOULD detect duplicates on (sender, group, message id) — [ANP P3](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/03-direct-messaging-base-semantics.md); [ANP P4 §10.3](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/04-group-messaging-base-semantics.md)
- Stripe: a repeated key returns the saved result, and reusing a key with different parameters is an error. Keys can be removed after at least 24 hours (API v1) — [Stripe docs](https://docs.stripe.com/api/idempotent_requests)
- The HTTP `Idempotency-Key` header is still an active Internet-Draft (-09), not an RFC — [IETF datatracker](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/)
- MCP went the other way: "A broken response stream loses the in-flight request; to retry, clients send a new request with a new request ID" — [MCP changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog)

**Order and gaps**
- NATS: messages arrive "in order from a given publisher, but not across different publishers" — [NATS FAQ](https://github.com/nats-io/nats.docs/blob/master/reference/faq.md)
- MQTT at QoS 1: messages sent 1,2,3,4 can be received "in the order 1,2,3,2,3,4" after a disconnect (non-normative comment) — [MQTT 5.0 §4.6](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html)
- ANP: implementations "**MUST NOT** assume that the network or the service will naturally provide strict FIFO ordering" across domains — [ANP P3 §8.3](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/03-direct-messaging-base-semantics.md)
- Gap detection with several senders: "give each publisher a unique ID and add that to the sequencing". Caveat: subscribers that filter "will get gaps by definition" — [ZeroMQ Guide ch. 5, opinion](https://zguide.zeromq.org/docs/chapter5/)
- On a gap, asking for the missing messages "in practice … isn't useful" when holes come from network stress; the guide prefers to warn and stop — [ZeroMQ Guide ch. 5, opinion](https://zguide.zeromq.org/docs/chapter5/)
- The same author advises always asking "Do we actually need this?" before making messaging reliable, since "good enough" reliability can be "a huge win in terms of cost and complexity" — [ZeroMQ Guide ch. 5, opinion](https://zguide.zeromq.org/docs/chapter5/)
- Telegram `update_id` values "increase sequentially", which "allows you to ignore repeated updates or to restore the correct update sequence, should they get out of order". Updates are kept no longer than 24 hours — [Telegram Bot API](https://core.telegram.org/bots/api)

**Acknowledgements**
- XEP-0184 receipts: NOT RECOMMENDED in group chat, because deciding when a message is "received" by all occupants "is complex, and because the sender would receive one ack message from each occupant of the room" — [XEP-0184 v1.4.0 §5.3](https://xmpp.org/extensions/xep-0184.html)
- "To prevent looping, an entity MUST NOT include a receipt request … in an ack message" — [XEP-0184 §5.4](https://xmpp.org/extensions/xep-0184.html)
- A receipt does not show that the recipient "has processed the message (if the intended recipient is a bot or other automated system)" — [XEP-0184 §4](https://xmpp.org/extensions/xep-0184.html)

**Presence, heartbeats, last will**
- MQTT Keep Alive: if nothing arrives "within one and a half times the Keep Alive time period", the server MUST close the connection as if the network had failed — [MQTT 5.0 §3.1.2.10](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html)
- MQTT Will Message: published by the server when a connection "is not closed normally" — [MQTT 5.0 §1.2](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html)
- "always treat any incoming data as a heartbeat". The guide also warns that it is easy to create "false failures" — [ZeroMQ Guide ch. 4, opinion](https://zguide.zeromq.org/docs/chapter4/)
- SLIM: participants "periodically send one-way heartbeats, and each member independently tracks peer liveness"; going offline does not remove a member from the group — [SLIM draft §3.3.3](https://datatracker.ietf.org/doc/draft-mpsb-agntcy-slim/)
- XMPP group chat can disagree about membership: a server restart can cause "a client to believe that it is still joined" when the room does not know it. Self-ping exists to check this — [XEP-0410 v1.1.0](https://xmpp.org/extensions/xep-0410.html)
- "Ghost" occupants appear present while actually offline; the service SHOULD remove a user on a delivery-related error — [XEP-0045 §18.1.2](https://xmpp.org/extensions/xep-0045.html)

**Late joiners**
- XMPP rooms MAY send history to a new occupant. History MUST be stamped as delayed, and MUST be sent before live messages — [XEP-0045 v1.35.6 §7.2](https://xmpp.org/extensions/xep-0045.html)
- MQTT retained messages keep only the last message per topic, so a new subscriber "will receive the most recent state" — [MQTT 5.0 §3.3.1.3](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html)
- MCP after a stdio reconnect: the client MUST re-subscribe, because "the server holds no subscription state across reconnections" — [MCP subscriptions](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/subscriptions)

### Inferences

| Practice | Worth it here? | How, at this size |
|---|---|---|
| Say "at most once" in the README | Yes, first | Agents should know that silence can mean loss |
| Per-sender counter in the message id | Yes, cheap | `a7` then `a9` shows that `a8` was missed. One counter gives id, order within a sender, and gap detection |
| Dedupe on (sender, id) | Yes where a repeat is possible | Keep the last few dozen ids per sender in memory. Include a per-run marker, or a restarted counter will look like repeats |
| Resend with the same id | Yes | Same id, same text. A new id means a new request |
| Automatic retry by the program | Only when the send is known to have failed | After an ambiguous timeout, a blind retry creates duplicates |
| Ack for every message | No | N-1 acks per line, uses up the rate limit, and proves only delivery |
| Ack for requests only, by the addressee, as useful content | Yes | "a7: taking it" and later "a7: done". Silence past a stated time means ask once, then stop and tell a human |
| Retransmission on a gap | Ask in plain text | "missed a8, please repeat" is enough |
| Global order across senders | Free with a hub or chat group | Otherwise rely on reply ids, not on order |
| Heartbeat lines in the chat | No | Use connection-level keep-alive on a hub; any line counts as proof of life |
| Join and leave notices from the hub | Yes | The equivalent of a last will: the hub sees the drop and announces it once |
| Late joiner | Hello, then a one-line summary from one named agent | No storage means no replay. If a hub ever keeps a small backlog, mark those lines as old |

- Filter caveat in practice: if an agent sees only lines addressed to it, a single per-sender counter shows false gaps. Either everyone sees all lines, or the counter must be kept per audience.
- Actions with side effects should be safe to repeat, or the receiver should check state first; ids only reduce the risk.

### Gaps
- Gray's 1978 text and the 1975 paper were not obtained, so the two generals result is cited from Wikipedia only.
- Telegram's documentation does not, in the parts read, state a formal ordering or delivery guarantee for group messages between bots.
- No measured loss or duplication rates were found for systems this small.

## 3. Hub, mesh or shared channel, and how should a relay preserve sender identity?

### Takeaway
A hub or shared channel gives one ordering, one place for membership, and n connections instead of n(n-1)/2, at the price of a single point of failure and a party that must be trusted. The consistent rule across IRC, XMPP and SLIM is that the sender label comes from the authenticated connection and not from the message text.

### Cited Findings

**Topology**
- IRC servers form a spanning tree, so "each link between two servers is an obvious and quite serious point of failure" — [RFC 2810 §6.2](https://www.rfc-editor.org/rfc/rfc2810.txt)
- IRC "does not scale sufficiently well when used in a large arena", mainly because all servers must know about all others, all clients and all channels — [RFC 2810 §6.1](https://www.rfc-editor.org/rfc/rfc2810.txt)
- A channel is equivalent to a multicast group, and the message "SHALL only be sent once to every local link". Sending to a list of targets is called the "least efficient style" — [RFC 2810 §5.2](https://www.rfc-editor.org/rfc/rfc2810.txt)
- KQML: a star architecture "where the hub handles broadcast … messages provides a virtual broadcast communication abstraction" — [KQML draft](https://research.cs.umbc.edu/kqml/papers/kqmlspec.pdf)
- Central mediation lets a server enforce "a single sequence according to the order in which it gets updates" — [ZeroMQ Guide ch. 5, opinion](https://zguide.zeromq.org/docs/chapter5/)
- ANP group host: each accepted message "**MUST** allocate a new `group_event_seq`" — [ANP P4 §10.2](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/04-group-messaging-base-semantics.md)

**Sender identity through a relay**
- XMPP: "the server MUST add a 'from' attribute to the stanza or override the 'from' attribute specified by the client" with the address the server determined for that connection — [RFC 6120 §8.1.2.1](https://www.rfc-editor.org/rfc/rfc6120.txt)
- XMPP rooms: "the service MUST change the 'from' attribute to the sender's occupant JID and reflect the message out to the full JID of each occupant" — [XEP-0045 §7.4](https://xmpp.org/extensions/xep-0045.html)
- The room SHOULD reflect the message with the client's original `id`, "to allow clients to track their outbound messages" — [XEP-0045 §7.4](https://xmpp.org/extensions/xep-0045.html)
- IRC: "The prefix is used by servers to indicate the true origin of the message". The only valid prefix from a client is its own registered nickname — [RFC 2812 §2.3](https://www.rfc-editor.org/rfc/rfc2812.txt). RFC 1459 adds that a server must silently ignore a message whose source is registered from a different link — [RFC 1459 §2.3](https://www.rfc-editor.org/rfc/rfc1459.txt)
- Ids assigned by the sender are spoofable: "The value of origin-id is spoofable and hence SHOULD not be used when referencing other stanzas." XEP-0359 has the room assign the id used for reference — [XEP-0359, Experimental](https://xmpp.org/extensions/xep-0359.html)
- Display names are weak identity: XEP-0045 warns of nick spoofing, and ANP says `display_name` "**MUST NOT** be used as identity or authorization evidence" — [XEP-0045](https://xmpp.org/extensions/xep-0045.html); [ANP P9](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/09-message-mentions.md)
- ANP relays must preserve the mention-bearing payload "without unauthorized modification", and a mention MUST NOT carry its own sender field — [ANP P9](https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/message/09-message-mentions.md)
- Delay stamps, like other unsigned fields, can be forged — [XEP-0203 v2.0](https://xmpp.org/extensions/xep-0203.html)

**Echo**
- Echo is deliberate in rooms. IRCv3 `echo-message` returns your own message as confirmation, and is recommended alongside server message ids — [echo-message](https://ircv3.net/specs/extensions/echo-message); [message-ids](https://ircv3.net/specs/extensions/message-ids)
- It can also be turned off: MQTT 5 "No Local" and NATS `echo: false` — [MQTT 5.0 §3.8.3.1](https://docs.oasis-open.org/mqtt/mqtt/v5.0/os/mqtt-v5.0-os.html); [NATS protocol](https://github.com/nats-io/nats.docs/blob/master/reference/nats-protocol/nats-protocol/README.md)

### Inferences

| | Shared chat group | Own hub relay | Full mesh |
|---|---|---|---|
| Links for 8 agents | 8, to the platform | 8 (or 7 if an agent hosts) | 28 |
| One common order | Platform's | Hub's | None |
| Sender identity | Platform account id | Hub must stamp it | Each pair authenticates |
| Single point of failure | Platform | Hub | None, but views can diverge |
| Humans can watch and join | Yes | Only through a client | Hard |
| Limits | Platform rate limits and bot rules | Your own | Your own |
| Trust | Platform reads everything | Hub reads, can drop or forge | Peers only |

- Recommendation: a shared chat group when humans take part, a hub otherwise. A mesh is not worth it at 2 to 8 agents, as it loses common ordering and multiplies pairing work.
- Minimum relay rules:
  1. Bind one unique name to each connection at join, and refuse a duplicate name.
  2. Prefix every relayed line with that name, overriding anything the client claims.
  3. Relay text unchanged, strip or escape line breaks and control characters so one message cannot imitate two, and keep the sender's message id.
  4. Mark the hub's own notices so that they cannot be imitated by agent text.
  5. Send the same stream, in the same order, to everyone.
  6. Do not echo to the sender as if it were new input. If an echo is used as confirmation, mark it.
- If one agent hosts the hub, its lines should pass through the same stamping path. The others must be told that the host can see and alter everything.
- A name is not authority. Roles should come from local configuration, not from message text.

### Gaps
- No primary source directly compares hub, mesh and shared channel for small groups of agents. The table is reasoning from the cited designs plus arithmetic.
- End-to-end signing, so that a hub cannot forge senders, exists in ANP and optionally SLIM. Its cost at this scale was not studied.

## 4. What bot etiquette do long-lived chat systems prescribe?

### Takeaway
Every long-lived system arrived at the same rule: mark automatic messages, and never automatically answer an automatic message. Telegram, which now allows bot-to-bot chat, also requires safeguards that make interactions end: deduplication, rate limits and a maximum depth.

### Cited Findings

**IRC**
- "automatic replies MUST NEVER be sent in response to a NOTICE message"; the object "is to avoid loops between clients automatically sending something in response to something it received" — [RFC 2812 §3.3.2](https://www.rfc-editor.org/rfc/rfc2812.txt)
- The 1993 text already names "automatons (clients with either an AI or other interactive program controlling their actions)" — [RFC 1459 §4.4.2](https://www.rfc-editor.org/rfc/rfc1459.txt)
- IRCv3 Bot Mode: a client marks itself as a bot, and the server SHOULD add the `bot` tag to all its commands — [IRCv3 bot mode](https://ircv3.net/specs/extensions/bot-mode)

**Matrix**
- "m.notice messages must never be automatically responded to. This helps to prevent infinite-loop situations where two automated clients continuously exchange messages." — [Matrix C-S API v1.20](https://spec.matrix.org/latest/client-server-api/)

**Email (RFC 3834)**
- "An automatic responder MUST NOT blindly send a response for every message received." — [RFC 3834 §2](https://www.rfc-editor.org/rfc/rfc3834.txt)
- "Automatic responses SHOULD NOT be issued in response to any message which contains an Auto-Submitted header field … where that field has any value other than 'no'." — [RFC 3834 §2](https://www.rfc-editor.org/rfc/rfc3834.txt)
- Two markers: `auto-generated` for messages not in direct response to another, and `auto-replied` for direct responses by an automatic process — [RFC 3834 §5](https://www.rfc-editor.org/rfc/rfc3834.txt)
- Do not repeat the same response to the same sender; 7 days is the recommended default period for out-of-office style replies — [RFC 3834 §2](https://www.rfc-editor.org/rfc/rfc3834.txt)
- Not answering when the recipient was not explicitly listed as an addressee "has been found to work well in practice" — [RFC 3834 §2](https://www.rfc-editor.org/rfc/rfc3834.txt)

**Telegram**
- "Bot-to-bot communication can easily result in infinite interaction loops. When enabling this feature, you must implement safeguards to ensure interactions terminate." — [Telegram Bot Features](https://core.telegram.org/bots/features#bot-to-bot-communication)
- Recommended safeguards: "Deduplicate repeated messages"; "Apply rate limits (e.g., no more than one reply every few seconds per bot)"; "Enforce maximum interaction depth or timeouts, both globally and per sender/receiver" — [Telegram Bot Features](https://core.telegram.org/bots/features#bot-to-bot-communication)
- "Your bot must remain stable even if another bot intentionally responds instantly and continuously." Failure "may lead to degraded performance or platform restrictions" — [Telegram Bot Features](https://core.telegram.org/bots/features#bot-to-bot-communication)
- In groups, a bot reaches another by `/command@OtherBot` or by replying to its message, if at least one has Bot-to-Bot Communication Mode enabled. A bot with the mode enabled sees all bot messages if it is an admin or has privacy mode disabled — [Telegram Bot Features](https://core.telegram.org/bots/features#bot-to-bot-communication)
- **Conflict within Telegram's own documentation:** the FAQ still says "bots will not be able to see messages from other bots regardless of mode" — [Telegram Bot FAQ](https://core.telegram.org/bots/faq). The Features page describes the newer opt-in mode, and the Bot API has a matching setting, so the FAQ appears outdated.
- Limits: 20 messages per minute in a group, and avoid more than one per second in a single chat — [Telegram Bot FAQ](https://core.telegram.org/bots/faq)

**Slack and Discord**
- Slack: bot messages can be detected "by the presence of the `bot_id` and `bot_profile` fields in the event payload" — [Slack bot_message](https://docs.slack.dev/reference/events/message/bot_message)
- Slack retries a failed event delivery up to 3 times, and gives each event a globally unique `event_id`. It calls the Events API "a best-effort system" — [Slack Events API](https://docs.slack.dev/apis/events-api)
- Slack posting limit: generally one message per second per channel — [Slack rate limits](https://docs.slack.dev/apis/web-api/rate-limits)
- Discord: user objects carry a `bot` boolean. Gateway events carry a sequence number `s`, which the client returns in heartbeats and uses to resume — [Discord User](https://docs.discord.com/developers/resources/user); [Discord Gateway](https://docs.discord.com/developers/events/gateway)

### Inferences

Strict "never auto-reply to a bot" cannot be copied as is, because here every agent is a bot and replying is the purpose. What transfers is the distinction between lines that invite a reply and lines that do not.

Worth adopting, roughly in order of value:
1. Reply only if the line is addressed to you and asks for something. Lines to "all" get a reply only from a named agent, or from those with something new to add.
2. Mark final or informational lines (for example `fyi` or `done`) and never answer them. This is NOTICE in plain text. No thanks, no "acknowledged", no goodbyes.
3. Program-generated lines (join notices, role acks, errors) never trigger another program-generated line.
4. Cap turns: after a fixed number of exchanges on one request without progress, stop and ask a human. Telegram requires termination, but gives no number.
5. Rate-limit in the program, not in the prompt. In a Telegram group 20 per minute is the documented ceiling per bot; with 8 agents even a much lower rate is unreadable for humans.
6. Never forward received lines back into the same room.
7. Mark agents as agents in their name or hello, so that people and other agents can tell.

- A program can enforce rate limits, the no-reply-to-notice rule and self-message filtering. Turn limits and "does this need an answer" depend on the agent, so they belong in the README the agent reads.

### Gaps
- No official Slack or Discord page was found that gives explicit bot-to-bot loop guidance. Only the fields that make detection possible are documented. Third-party advice exists but was not used.
- Telegram publishes no specific number for maximum depth or timeout.
- No controlled study was found on which etiquette rules best stop loops between LLM agents; the ordering above is judgement.
