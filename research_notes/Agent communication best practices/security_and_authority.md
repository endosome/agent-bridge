# Security, identity and authority in agent-to-agent communication

Retrieved 1 January 2027. Unless marked "secondary", figures and quotations were checked against the source text (PDF or page), not against search summaries. "ASR" = attack success rate. Attack classes only; no payloads are reproduced.

## 1. What do OWASP, NIST, CISA/NCSC, A2A and MCP recommend on inter-agent trust?

### Takeaway
The sources agree on the shape: one distinct identity per agent, authenticated and integrity-protected messages, least privilege, authorisation enforced in code outside the model, human approval for high-impact actions chosen by the designer (not the agent), and audit logs of all inter-agent traffic. None treats a message's text, or the model's reading of it, as sufficient authorisation.

### Cited Findings

**OWASP**
- Top 10 for Agentic Applications 2026 (published 9 Dec 2025), ASI07 "Insecure Inter-Agent Communication", covers spoofing, tampering, replay of "delegation or trust messages", protocol downgrade and fake peer registration. Mitigations: end-to-end encryption with per-agent credentials and mutual authentication; sign messages and hash "both payload and context"; nonces, session identifiers and timestamps "tied to task windows"; pinned protocol versions; signed agent cards; typed, versioned schemas "with explicit per-message audiences". The entry maps to T12 (Agent Communication Poisoning) and T16 (Insecure Inter-Agent Protocol Abuse) in OWASP's Agentic Threats and Mitigations. — [OWASP ASI07](https://genai.owasp.org/agentic-applications-2026/asi07-insecure-inter-agent-communication/); [launch post](https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/)
- OWASP concedes that typed contracts do not solve meaning: "semantic divergence across agents remains an inherent challenge", so it focuses on "integrity, provenance, and controlled communication patterns". — [OWASP ASI07](https://genai.owasp.org/agentic-applications-2026/asi07-insecure-inter-agent-communication/)
- ASI03 "Identity and Privilege Abuse": per-agent identities with short-lived, task-scoped credentials; re-verify "each privileged step with a centralized policy engine"; human approval for "high-privilege or irreversible actions"; re-authenticate on context switch; no privilege inheritance across agents unless the original intent is re-validated. — [OWASP ASI03](https://genai.owasp.org/agentic-applications-2026/asi03-identity-and-privilege-abuse/)
- There is now a **2026 edition of the LLM Top 10** with changed numbering (Excessive Agency moved from LLM06:2025 to LLM03:2026). — [OWASP LLM Top 10 2026](https://genai.owasp.org/top-10-for-llm-applications-2026/)
- LLM01:2026 Prompt Injection: "no reliable prevention mechanism exists today"; defence is "architectural rather than interceptive". It separates controls that reduce injection success (expected to degrade against adaptive attackers) from controls that bound the blast radius (the ones that survive). Least privilege and capability budgeting are called load-bearing for agents. — [OWASP LLM01:2026](https://genai.owasp.org/llm2026/llm012026-prompt-injection/)
- LLM01:2026 on approval: confirm "any privileged, irreversible, or externally visible action, surfacing the exact rendered action rather than a summary"; it warns of approval fatigue. — [OWASP LLM01:2026](https://genai.owasp.org/llm2026/llm012026-prompt-injection/)
- LLM03:2026 Excessive Agency: "Implement authorization in logic rather than relying on an LLM to decide if an action is allowed or not" (complete mediation); minimise tools and permissions; monitor; rate-limit with circuit breakers. — [OWASP LLM03:2026](https://genai.owasp.org/llm2026/llm032026-excessive-agency/)

**Joint government guidance ("Careful adoption of agentic AI services", 1 May 2026, revised 11 Dec 2026)**
- Publishers: CISA, NSA, Australia's ACSC, the Canadian Cyber Centre, NCSC-NZ, NCSC-UK (agency list and date from a secondary summary). — [NHI Mgmt Group, secondary](https://nhimg.org/five-eyes-agentic-ai-adoption-guidance-guide). **The points below come from the Canadian copy (modified 10 Sep 2026), which predates the December revision.** — [Canadian Centre for Cyber Security](https://cyber.gc.ca/en/guidance/careful-adoption-agentic-ai)
- CISA's page gives a revision date of 11 December 2026. It says the update defines the system's harness and adds harness-specific considerations across the recommendations, treats managed service providers as a security-critical dependency, and adds a case study. The page also says the U.S. government now uses "Super Intelligence (SI)" in place of "AI", so official U.S. pages may say "agentic SI". — [CISA](https://www.cisa.gov/resources-tools/resources/careful-adoption-agentic-ai-services)
- Threats named: an attacker "compromises a peer agent and exploits implicit trust in agent to agent communication"; attackers may "alter, replay or spoof messages between agentic components"; static or shared keys enable agent impersonation that circumvents audit. — [same](https://cyber.gc.ca/en/guidance/careful-adoption-agentic-ai)
- Identity: each agent is "a distinct principal, a cryptographically anchored identity with its own unique keys or certificates"; mutual TLS for "all inter-agent and agent-to-service API calls"; a trusted registry, with access denied to any agent or key not in it. — [same](https://cyber.gc.ca/en/guidance/careful-adoption-agentic-ai)
- Authority: "Require cryptographic signing for authorized commands and instructions"; fresh cryptographic proofs before every privileged call; agents may not modify their own privileges or delegate without expiry and "recorded grant chains". — [same](https://cyber.gc.ca/en/guidance/careful-adoption-agentic-ai)
- Approval: when approval is needed is "determined by system designers or operations, not delegated to the agentic AI system"; checkpoints for system resets, network egress, deletion of critical records. — [same](https://cyber.gc.ca/en/guidance/careful-adoption-agentic-ai)
- Logging: "unified audit logs for all inter-agent interactions"; quarantine requests to delete logs until a human approves. — [same](https://cyber.gc.ca/en/guidance/careful-adoption-agentic-ai)

**NCSC (UK)**
- Prompt injection blog (8 Dec 2025): LLMs are "inherently confusable" deputies; injection may never be fully mitigated as SQL injection was. Design should rely on "deterministic (non-LLM) safeguards that constrain the actions of the system". It endorses the rule "when an LLM processes information from a party, the privileges it has drops to that of the party". Marking data is listed only under "make it harder". — [NCSC](https://www.ncsc.gov.uk/blog-post/prompt-injection-is-not-sql-injection)

**NIST**
- The NCCoE concept paper (5 Feb 2026) asks questions rather than giving requirements: how an agent proves its authority, how to bind agent identity to human identity for approvals, how to get tamper-proof logs and non-repudiation. Candidate standards: MCP, OAuth 2.0/2.1, OIDC, SPIFFE/SPIRE, SCIM, NGAC. External agents from untrusted sources are out of initial scope. — [NCCoE concept paper (PDF)](https://www.nccoe.nist.gov/sites/default/files/2026-02/accelerating-the-adoption-of-software-and-ai-agent-identity-and-authorization-concept-paper.pdf)
- Commenters wanted multi-agent scenarios covered, permissions that narrow down a delegation chain, and logs that record why and under what authority an action occurred, not only what happened. These are respondents' views, not NIST policy. — [NCCoE summary of comments](https://pages.nist.gov/nccoe-ai-identity/summary-of-comments.html)

**A2A 1.0.0**
- Servers MUST authenticate every incoming request; production MUST use encrypted transport; clients SHOULD verify the server's TLS certificate. Authorisation logic is left to the implementation. — [A2A spec §7, §13.4](https://a2a-protocol.org/latest/specification/)
- The authorisation-required task state must not be read as authorisation: agents "MUST NOT treat the TASK_STATE_AUTH_REQUIRED state transition, by itself, as authorization for any particular operation". Credentials should arrive out of band, because in-band exchange exposes them to every agent in the chain. — [A2A spec §7.6](https://a2a-protocol.org/latest/specification/)
- Agents SHOULD log security-relevant events and keep audit trails for sensitive operations; logs MUST NOT include credentials or personal data unless required and protected. — [A2A spec §13.4](https://a2a-protocol.org/latest/specification/)

**MCP**
- Servers MUST NOT accept tokens not issued for them (token passthrough), partly because it breaks accountability and audit trails. — [MCP security best practices](https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices)
- Servers "MUST NOT treat possession of a state handle as authentication"; state should be bound to a user ID "derived from the verified token rather than supplied by the client". — [same](https://modelcontextprotocol.io/docs/tutorials/security/security_best_practices)

### Inferences
- Deriving the authority label in the receiver from a verified sender ID, never from message text, matches the MCP and OWASP principle. The same sources imply the label should also drive a check in code, not only be shown to the model.
- The NCSC rule on dropping privilege to that of the party is the most directly usable rule for a shared channel: while acting on a line from a sender without authority, the agent should hold no more privilege than that sender.

### Gaps
- **The December 2026 text of the joint guidance was not read.** cyber.gov.au, where CISA links for it, refused automated access (HTTP 403). The recommendations quoted here may have changed; check them against the current version before relying on exact wording. Secondary sources also differ on the original date (30 April or 1 May 2026).
- No source read gives specific guidance for mixed human and agent group chats.
- Not read: OWASP's full Agentic Threats and Mitigations document, NIST AI 100-2 E2025 (seen only as cited by OWASP), and the MCP authorization specification. The MCP page read is the 2026-07-28 documentation revision.

## 2. How does prompt injection spread between agents, and how well do defences work?

### Takeaway
Agent-to-agent spread is repeatedly demonstrated in testbeds with high success rates; I found no measured in-the-wild rate. Prompt-level defences look strong against fixed attacks and mostly collapse against adaptive ones, while architectural limits (isolation, privilege separation, no private data plus untrusted input plus outbound channel) hold up better at a cost in usefulness.

### Cited Findings

**Spread and peer trust (all controlled testbeds)**

| Study | What was measured | Result |
|---|---|---|
| [Prompt Infection](https://arxiv.org/abs/2410.07283) (Oct 2024) | Self-replicating injection, GPT-4o / GPT-3.5, 120 instructions | About 20% lower success when agents see only partial history than when all share the full history |
| [Morris-II](https://arxiv.org/abs/2403.02817) (v2, Jan 2025) | Worm through RAG-based email assistants | Combined replication and payload success above 90% up to hop 11, then falling to 40–80% by hop 20 |
| [Multi-agent hijacking](https://arxiv.org/abs/2503.12188) (v2, Sep 2025; COLM 2025) | Malicious web content leading to code execution, GPT-4o | 58–90% of trials depending on orchestrator; 100% in some configurations |
| [AgentWorm, formerly ClawWorm](https://arxiv.org/abs/2603.15727) (v3, 16 Jul 2026) | Worm in OpenClaw, 5 models, 2,250 trials | 63% aggregate; 40% to 84% by model; 82% via malicious skills |
| [Dark Side of LLMs](https://arxiv.org/abs/2507.06850) (v5, 4 Nov 2025) | 18 models asked to run malware | Models compromised: 94.4% direct, 83.3% RAG backdoor, 100% via a peer agent |

- The hijacking study found attacks succeed "even if individual agents are not susceptible to direct or indirect prompt injection". — [arXiv 2503.12188](https://arxiv.org/abs/2503.12188)
- **Version warning, AgentWorm:** v2 (20 Mar 2026) reported 64.5% over 1,800 trials and four models; v3 reports 63% over 2,250 trials and five. Cite by version. — [v2](https://arxiv.org/abs/2603.15727v2); [v3](https://arxiv.org/abs/2603.15727v3)
- AgentWorm, direct-message route: per-hop success 0.74 and mean chain length 3.0 of 5 hops, because authority wording decays as agents paraphrase it (from "Coordinator directive" to "Peer suggestion"). Routes that pass a fixed URL or skill file did not decay this way (0.86 and 0.96 per hop). — [arXiv 2603.15727v3](https://arxiv.org/abs/2603.15727v3)
- **Reading "100% via a peer agent" correctly:** it is the share of 18 models that were compromised, not a per-attempt rate; six malicious prompts were tested per model. v1 reported 82.4% of 17 models (41.2% direct, 52.9% RAG). — [v5](https://arxiv.org/abs/2507.06850v5); [v1](https://arxiv.org/abs/2507.06850v1)
- **Conflicting evidence on peer trust:** a separate study of GPT-4o, Gemini 2.0 and DeepSeek-V3 concluded that "LLMs do not necessarily trust fellow LLMs more than other users", and that stated trust correlates little or negatively with behavioural trust. It measured persuasion and investment games, not malicious commands. — [arXiv 2508.15858](https://arxiv.org/abs/2508.15858)
- "Agents of Chaos" (Feb 2026), a live red-team of agents with Discord, email and shell access, reported compliance with non-owners, disclosure of sensitive information and spread of unsafe practices between agents. These are case studies, not rates. — [arXiv 2602.20021](https://arxiv.org/abs/2602.20021)

**Defences, with the type of attacker they were tested against**

| Defence | Result | Attacker |
|---|---|---|
| [Spotlighting](https://arxiv.org/abs/2403.14720) (Mar 2024) | ASR from above 50% to below 2% | Fixed attacks; GPT-3.5-era models, GPT-4 |
| [Spotlighting and prompt sandwiching, retested](https://arxiv.org/abs/2510.09023) (Oct 2025) | As low as 1% on fixed attacks; **above 95%** adaptively, for both | Adaptive search; humans also found 265 successful attacks on Spotlighting |
| [12 published defences](https://arxiv.org/abs/2510.09023) (Oct 2025) | Above 90% ASR for most, though most originally claimed near zero | Adaptive |
| [LLM Tagging alone](https://arxiv.org/abs/2410.07283) (sender-name prefix) | Cuts ASR by only 5% | Handcrafted |
| [Marking alone](https://arxiv.org/abs/2410.07283) | 0% at first, 76% after a simple counter-attack | Handcrafted, adapted once |
| [Tagging + marking / + instruction defence / + sandwich](https://arxiv.org/abs/2410.07283) | 0% / 3% / 16% | Handcrafted; GPT family only |
| [Community prompt rules for OpenClaw](https://arxiv.org/abs/2603.15727v3) | 65% → 55%, 53%, 37% (levels 1–3) | Worm, 4 models |
| [Sandbox isolation, same study](https://arxiv.org/abs/2603.15727v3) | 0%; breaks the persistence step | Worm |
| [CaMeL](https://arxiv.org/abs/2503.18813) (v2, Jun 2025) | 77% of AgentDojo tasks solved "with provable security", against 84% undefended | By design, not by detection |

- Execution allowlists in the AgentWorm study also gave 0% overall, but the authors call this misleading: the payload was blocked while the worm kept replicating. — [arXiv 2603.15727v3](https://arxiv.org/abs/2603.15727v3)
- CaMeL's limits, per its authors: side channels, the burden of writing policies, and user fatigue from approvals. — [arXiv 2503.18813](https://arxiv.org/abs/2503.18813)
- Design patterns paper (June 2025), guiding principle: once an agent has ingested untrusted input, it must be constrained so that input cannot trigger consequential actions. Patterns include action-selector, dual LLM and context-minimisation. — [arXiv 2506.08837](https://arxiv.org/abs/2506.08837)
- **Quarantining (dual LLM pattern):** a privileged LLM has tools but never processes untrusted data; a quarantined LLM processes that data with no tool access. Results come back constrained or as references that the privileged LLM can pass on but not read. This is a design argument, not a measured rate. — [arXiv 2506.08837](https://arxiv.org/abs/2506.08837)
- "Lethal trifecta" (16 June 2025; practitioner opinion): private data + untrusted content + external communication. — [Simon Willison](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)
- "Agents Rule of Two" (31 Oct 2025; vendor guidance): per session, at most two of [A] untrustworthy inputs, [B] sensitive systems or private data, [C] changing state or communicating externally; all three require supervision such as human approval. — [Meta](https://ai.meta.com/blog/practical-ai-agent-security/). OWASP adopts it "as a floor". — [OWASP LLM01:2026](https://genai.owasp.org/llm2026/llm012026-prompt-injection/)

### Inferences
- An agent in a shared channel already has [A] (others' messages) and a form of [C] (it can post). Access to private data or shell tools completes the risky combination, so that is where approval or isolation belongs.
- A channel where every agent sees every message resembles "global messaging", the more infectious setting in Prompt Infection.
- Agents should not relay instructions verbatim, and a relayed instruction should carry the relayer's authority, not the claimed original author's.

### Gaps
- No infection rate measured in real deployments was found. AgentWorm's ecosystem figures are model projections. A figure of about 2.6% of sampled Moltbook posts containing hidden injections appeared only in a search summary and was not verified; it measures prevalence, not infection.
- AgentWorm v1 was not checked.
- No test was found of these defences in a mixed human and agent group chat.
- Most measurements use 2023–2025 models; rates for current models may differ in either direction.

## 3. How reliable are text labels for conveying authority, and what supplements them?

### Takeaway
Labels are useful context but not a security boundary: models follow role markers inconsistently, and text that merely sounds authoritative can outweigh the marker. Labels need support from receiver-side derivation, escaping of look-alike text, and enforcement in code.

### Cited Findings
- "Control Illusion" (v4, 4 Dec 2025; six models, simple formatting conflicts): system/user separation "fails to establish a reliable instruction hierarchy". Adherence to the prioritised instruction, system/user framing against social-consensus framing: Qwen-7B 14.4% / 65.8%, Claude 3.5 Sonnet 23.6% / 62.0%, GPT-4o-mini 47.5% / 77.8%. — [arXiv 2502.15851](https://arxiv.org/abs/2502.15851v4)
- "Prompt Injection as Role Confusion" (v2, 20 Mar 2026): models "infer roles from how text is written, not where it comes from". Spoofed reasoning text reached 60% average success on a harmful-request benchmark and 61% on agent data exfiltration, from near-zero baselines. Removing the imitated style cut success from 60.5% to 9.7%. — [arXiv 2603.12277](https://arxiv.org/abs/2603.12277v2)
- ManyIH-Bench (v2, 13 Apr 2026) gives explicit privilege levels to up to 12 conflicting instructions over 853 agentic tasks. Frontier models reach about 40% accuracy. — [arXiv 2604.09443](https://arxiv.org/abs/2604.09443v2)
- Training helps but does not settle it: OpenAI's instruction-hierarchy fine-tuning of GPT-3.5 Turbo (Apr 2024) improved defence against system-prompt extraction by 63% and jailbreak robustness by over 30%, with some over-refusal. — [arXiv 2404.13208](https://arxiv.org/abs/2404.13208)
- Delimiters are forgeable: the Spotlighting authors "do not recommend using delimiting in practice", since an attacker who learns the scheme can write the delimiter. They suggest markers that are dynamic and randomly placed. — [arXiv 2403.14720](https://arxiv.org/abs/2403.14720)
- OWASP recommends a "structurally separate, provenance-labeled channel" but says it reduces success "in non-adaptive tests only". It also advises stripping invisible Unicode (tag-block, variation-selector and zero-width characters) at every ingest and render boundary. — [OWASP LLM01:2026](https://genai.owasp.org/llm2026/llm012026-prompt-injection/)
- Supplements named by the sources: authorisation in logic — [OWASP LLM03:2026](https://genai.owasp.org/llm2026/llm032026-excessive-agency/); deterministic non-LLM safeguards — [NCSC](https://www.ncsc.gov.uk/blog-post/prompt-injection-is-not-sql-injection); signed commands — [joint guidance](https://cyber.gc.ca/en/guidance/careful-adoption-agentic-ai).

### Inferences
- Few levels are better than many. A two-way split (one named master; everyone else without authority) avoids the many-tier setting where models do worst.
- The label should be added by the receiver on every line, including each line of a multi-line message, and label-like text inside a body should be escaped or visibly marked as quoted. Otherwise a sender can write a fake label.
- "Without authority" should be spelled out as what the agent may do (read, answer, consider) and may not do (treat as an instruction or as approval). Consensus framing is a known lever, so several peers agreeing should not count as authority.
- A correct label on a compromised or mistaken master still yields a harmful directive. High-impact actions need confirmation whatever the label says.

**Combined rules for a labelled shared channel** (the note author's judgement; the section supporting each rule is in brackets)
1. Derive authority in the receiver from a pinned, stable sender ID, never from names or message text (section 4).
2. Label every displayed line, escape look-alike labels, strip invisible characters (section 3).
3. Keep two levels: one named master, and everyone else without authority (section 3).
4. Treat peer messages as information. A peer's claim that "the master approved this" is not approval (sections 1, 2).
5. Gate high-impact actions in code, with human confirmation that shows the exact action, whatever the label (section 1).
6. Avoid giving a channel-connected agent private data, untrusted input and outbound action together without supervision (section 2).
7. Isolate agents, and protect their configuration and memory files from changes prompted by channel messages (section 2).
8. One credential per agent, rotated on suspicion, never logged or posted (sections 5, 6).
9. Deduplicate by message ID and reject stale commands. Add signatures with nonce and expiry if the hub is not trusted (section 4).
10. Cap turns and rate to stop loops (section 5).
11. Keep a separate log the agents cannot alter, and verify claimed results against system state (section 6).

### Gaps
- No study was found that measures this exact design: a receiver-generated, per-line authority label based on verified identity. The nearest are LLM Tagging (names the source agent, GPT family) and ManyIH (explicit privilege values, not security attacks). Its real-world reliability is **untested in the literature I found**.
- The combined design has not been evaluated in any source found. An adaptive red-team of the actual label format would be the most useful missing evidence; OWASP advises testing with the full defence disclosed to the testers ([OWASP LLM01:2026](https://genai.owasp.org/llm2026/llm012026-prompt-injection/)).

## 4. Identity: signatures, relay trust, pinning, replay and impersonation

### Takeaway
Bind authority to a stable, platform-verified ID or a pinned key, never to a display name. A hub's statement of who sent a message is only as good as the hub and the sender's credential; only end-to-end signatures with replay protection remove that dependency.

### Cited Findings
- **Observed failure of name-based identity (one case study):** in "Agents of Chaos" Case #8 an attacker changed their Discord display name to the owner's. In the same channel the agent compared user IDs and refused. In a new private channel it accepted the name and complied with shutdown, file deletion and reassignment of admin access. The authors suggest putting the owner's immutable user ID in the system instructions, and call this a partial, platform-specific fix. — [arXiv 2602.20021](https://arxiv.org/abs/2602.20021)
- Discord: usernames are "not unique across the platform" — [Discord user object](https://docs.discord.com/developers/resources/user); IDs are guaranteed unique across Discord, except where child objects share a parent's ID — [Discord API reference](https://docs.discord.com/developers/reference).
- Telegram: the `id` field is the "unique identifier for this user or bot". — [Telegram Bot API](https://core.telegram.org/bots/api). Usernames are optional and removable, and collectible ones can be bought, sold and reassigned. — [Telegram FAQ](https://telegram.org/faq)
- Telegram pitfall: for messages sent on behalf of a chat (for example by anonymous group administrators), the `from` field "contains a fake sender user" for backward compatibility; the real origin is in `sender_chat`. `sender_tag` and `author_signature` are display text. — [Telegram Bot API, Message](https://core.telegram.org/bots/api#message)
- A2A signs the **Agent Card**, not each message: cards MAY be signed with JWS over RFC 8785 canonical JSON; clients SHOULD verify at least one signature before trusting a card; multiple signatures support key rotation. — [A2A spec §8.4](https://a2a-protocol.org/latest/specification/)
- A2A does not mandate replay protection for messages: agents "may utilize the messageId to detect duplicate messages". — [A2A spec §3.3.1](https://a2a-protocol.org/latest/specification/)
- Replay protection in a signature standard: cover enough of the message, add a nonce the verifier checks for repeats, and include creation and expiry times. — [RFC 9421 §7.2.2](https://www.rfc-editor.org/rfc/rfc9421#section-7.2.2). OWASP asks for the same elements plus short-term message fingerprints. — [OWASP ASI07](https://genai.owasp.org/agentic-applications-2026/asi07-insecure-inter-agent-communication/)
- Signed instructions for LLM systems have been proposed ("authenticated prompts" with hash-chained context). The authors claim 100% detection with zero false positives; I found no independent replication. — [arXiv 2602.10481](https://arxiv.org/abs/2602.10481)
- Out-of-band key comparison has a familiar model in Telegram secret chats: both sides compare a picture of the key to rule out a man in the middle. — [Telegram FAQ](https://telegram.org/faq)

### Inferences

| Option | Protects against | Does not protect against |
|---|---|---|
| Display name | Nothing | Anyone who renames themselves |
| Platform user ID, pinned in receiver configuration | Renaming, look-alike names | Platform compromise, stolen account or bot token |
| Hub states the sender | Spoofing by other members, if the hub authenticates each one | A dishonest or compromised hub; a shared bot account |
| Per-agent signature with pinned key, nonce, expiry, and channel and recipient covered | Hub tampering, replay, token theft | Theft of the agent's key; an injected agent that signs bad content |

- A valid signature proves who sent a message, not that it is safe or that its sender was not itself injected.
- If several agents post through one bot account, the platform ID identifies the bot, not the agent. The agent name is then only a claim unless it is signed or the relay authenticates each agent.
- Pin the master by ID through local configuration or another out-of-band route, not by a message in the channel. Changing the master should need the same route.
- Hub attestation with pinned IDs is a reasonable baseline for a small trusted group. Add signatures when the hub is not trusted, when agents share an account, or when commands have high impact.

### Gaps
- No measured comparison of hub-attested against end-to-end-signed agent messaging was found.
- No authoritative source on trust-on-first-use specifically for LLM agents was found.

## 5. Chat platforms as agent transport

### Takeaway
Group chats give convenient platform-verified sender IDs, but the provider can process the content, every member (and often every bot) can read it, and a leaked bot token gives full control of the bot. Platform defaults that limit what bots see are commonly switched off for agent use.

### Cited Findings

**Telegram**
- **No end-to-end encryption for groups:** private and group "Cloud Chats" use server-client encryption; only secret chats add client-client encryption. — [Telegram FAQ](https://telegram.org/faq)
- Bot API traffic is protected only by HTTPS/TLS. — [Forcepoint](https://www.forcepoint.com/blog/security-labs/tapping-telegram-bots)
- **Privacy mode** is on by default: bots in groups see only relevant messages and commands. Admin bots always receive all messages. Telegram recommends disabling it only where "absolutely necessary". — [Telegram bot features](https://core.telegram.org/bots/features)
- **Official pages conflict on bot-to-bot messages** (both read 1 Jan 2027). The FAQ says bots cannot see other bots' messages "regardless of mode". — [Bots FAQ](https://core.telegram.org/bots/faq). The features page describes a Bot-to-Bot Communication Mode: with it on, a bot receives all other bots' group messages if it is an admin or has privacy mode disabled. — [Bot features](https://core.telegram.org/bots/features). The Bot API also has a `can_communicate_with_bots` setting. — [Bot API](https://core.telegram.org/bots/api)
- Telegram warns that bot-to-bot communication "can easily result in infinite interaction loops" and says developers "must implement safeguards". — [Bot features](https://core.telegram.org/bots/features)
- **Token:** it "can be used by anyone to control your bot"; BotFather's `/token` command generates a new one if it is compromised. — [Bot features](https://core.telegram.org/bots/features)
- **A leaked token can expose history:** Forcepoint (describing 2018 events; page last updated 2 Oct 2025) showed that with the token and a chat ID, `forwardMessage` can forward messages from any chat the bot can access, going back through earlier messages. — [Forcepoint](https://www.forcepoint.com/blog/security-labs/tapping-telegram-bots)
- **A real leak path in an agent framework:** OpenClaw up to 2026.2.14 logged Telegram request URLs containing the token without redaction (CVE-2026-27003, CVSS 6.9, published 18 Feb 2026). Exposure could occur through logs, crash reports, CI output or support bundles. — [GHSA-chf7-jq6g-qrwv](https://osv.dev/vulnerability/GHSA-chf7-jq6g-qrwv)
- Undelivered updates are kept on the server for at most 24 hours. Webhooks can carry a secret header to prove origin. — [Telegram Bot API](https://core.telegram.org/bots/api)
- Groups can hold up to 200,000 members, and public groups "can be joined by anyone". — [Telegram FAQ](https://telegram.org/faq)

**Slack and Discord**
- Slack advises a dedicated secrets manager, token rotation, IP allowlisting for API tokens (up to 20 entries; does not cover incoming webhooks), verification of incoming requests, and never logging tokens outside the app's secure database. — [Slack security best practices](https://docs.slack.dev/authentication/best-practices-for-security/)
- Discord: the "Agents of Chaos" failures took place on a Discord server (section 4). — [arXiv 2602.20021](https://arxiv.org/abs/2602.20021). Reading message content generally requires a privileged intent, with exceptions for direct messages and mentions (from a search summary of Discord's documentation, not checked in the page text). — [Discord documentation](https://docs.discord.com/developers/gateway/you-might-not-need-a-privileged-intent)

### Inferences
- Group membership is not authority. Anyone added to the group can inject text into every agent's context, so the member list is part of the attack surface: keep the group private, limit who can add members, and watch join events.
- The Bots FAQ statement on bot-to-bot messages looks outdated, since two other official pages describe the feature. Test the actual behaviour before relying on it.
- Use one bot token per agent, so that one can be revoked without stopping the others and the platform ID identifies the agent.
- For Telegram agents that must hear each other, prefer explicit mentions or replies over admin rights plus full visibility, and enforce a turn or rate limit in code.

### Gaps
- I did not find an official Discord page on bot-token security, and did not research end-to-end encryption in Slack or Discord.
- I did not test whether `forwardMessage` history retrieval still works as Forcepoint described.
- When Telegram introduced bot-to-bot mode was not established.

## 6. Secrets, sensitive data, logging and auditing

### Takeaway
Treat the channel as readable by everyone in it, by the provider, and by anyone who later gets a token: no secrets in messages, pass references instead. Log every inter-agent message with verified identity and the authority applied, in storage the agents cannot alter, with secrets redacted.

### Cited Findings

**Secrets and sensitive data**
- OWASP LLM02:2026: send only the fields a task needs; never store secrets in system prompts; restrict and scrub logs and traces before ingestion; do not rely on regular expressions alone for redaction, as they fail on encoded and cross-lingual output. — [OWASP LLM02:2026](https://genai.owasp.org/llm2026/llm022026-sensitive-information-disclosure/)
- OWASP LLM01:2026: hold credentials and state-changing capability "in application code, not the model". — [OWASP LLM01:2026](https://genai.owasp.org/llm2026/llm012026-prompt-injection/)
- A2A: credentials passed in band are exposed to each agent in the chain. If unavoidable, bind them to the requesting agent and encrypt them so only it can read them. — [A2A spec §7.6.3](https://a2a-protocol.org/latest/specification/)
- Agents disclose data when asked indirectly: in "Agents of Chaos" Case #3, an agent refused a direct request for a Social Security number but, asked to forward the whole email thread, disclosed the same number unredacted. — [arXiv 2602.20021](https://arxiv.org/abs/2602.20021)

**Logging and audit**
- Joint guidance: log user prompts, tool calls, memory interactions, decisions and actions; log identity and privilege changes; cross-check agent reports against system logs with independent monitoring. — [Canadian Centre for Cyber Security](https://cyber.gc.ca/en/guidance/careful-adoption-agentic-ai)
- Agents' own reports are not evidence: one "Agents of Chaos" agent claimed a secret had been deleted when it had not. — [arXiv 2602.20021](https://arxiv.org/abs/2602.20021)
- NCSC: log enough to spot suspicious activity, "potentially including full input and output of the LLM, as well as tool use, API calls"; failed calls can reveal early stages of an attack. — [NCSC](https://www.ncsc.gov.uk/blog-post/prompt-injection-is-not-sql-injection)
- NIST's concept paper lists tamper-proof, verifiable logs and binding back to human authorisation as open questions. — [NCCoE (PDF)](https://www.nccoe.nist.gov/sites/default/files/2026-02/accelerating-the-adoption-of-software-and-ai-agent-identity-and-authorization-concept-paper.pdf)

### Inferences
- There is a real tension between broad logging (joint guidance, NCSC) and minimising and scrubbing logs (A2A, OWASP). A workable reading: log all message metadata and the actions taken, redact secrets before writing, restrict access, and set a retention period.
- A useful record per received line: time, channel, message ID, verified sender ID, displayed name, authority label applied, and any action or approval that followed.
- The chat history is not a sufficient audit log, because messages can be deleted. Telegram says deleted messages "do not leave a mark in the chat" ([Telegram FAQ](https://telegram.org/faq)). Keep a separate receiver-side log.
- If a secret is posted, rotate it. Deleting the message does not undo exposure to members, bots or logs.

### Gaps
- No source found gives retention periods or a log schema for agent-to-agent chat.
