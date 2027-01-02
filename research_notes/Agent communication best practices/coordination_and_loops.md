# Coordination, turn-taking and loop control in groups of LLM agents (as of 2027-01-01)

Reading guide. **[E]** = measured in a study; **[V]** = vendor's own measurement or field report, not independently checked; **[G]** = official guidance or documented product behaviour, no evidence offered. arXiv papers were read as full text unless marked "abstract only". Most vendor pages were read through a summarising fetch tool, so treat their short quotes as close to, not guaranteed to be, verbatim. "Preprint" means no peer-reviewed venue was seen in the arXiv record. Pages with no date shown (framework docs, A2A specification, Telegram pages, OpenAI guide) are undated here and were read on 2027-01-01.

## 1. What do failure studies find, and how often does each failure occur?

### Takeaway
Failures are mostly about system design, missing stop rules and poor modelling of what others are doing, not about a lack of messages. In two-agent coding, talking reduced edit collisions but did not significantly raise task success. Results got worse as agents were added, in both a small coding test (2 to 4 agents) and a larger data-sharing benchmark (2 to 100).

### Cited Findings

**MAST, "Why Do Multi-Agent LLM Systems Fail?"** (Cemri et al., v1 2025-03-17, v3 2025-10-26)
- [E] What was measured: 1,642 annotated traces from 7 frameworks (GPT-4 and Claude model families) on coding, maths and general tasks. An LLM annotator did the large-scale labelling after validation against humans. Failure rates on 7 open-source systems were 41% to 86.7% — [MAST v3](https://arxiv.org/html/2503.13657v3)
- [E] Frequencies, as shares of observed failures (category totals are my sums of the per-mode figures) — [MAST v3](https://arxiv.org/html/2503.13657v3):

| Category | Failure mode | Share |
| --- | --- | --- |
| **System design, 44.2%** | Step repetition | 15.7% (largest single mode) |
| | Unaware of termination conditions | 12.4% |
| | Disobeys task specification | 11.8% |
| | Loses conversation history | 2.8% |
| | Disobeys role specification | 1.5% |
| **Inter-agent misalignment, ~32.3%** | Reasoning does not match action | 13.2% |
| | Task derailment | 7.4% |
| | Wrong assumption instead of asking | 6.8% |
| | Conversation reset | 2.2% |
| | Ignores another agent's input | 1.9% |
| | Withholds information | 0.85% |
| **Task verification, 23.5%** | Incorrect verification | 9.1% |
| | No or incomplete verification | 8.2% |
| | Premature termination | 6.2% |

- [E] Small design changes helped: clearer roles, with the superior agent getting the final say, gave +9.4% task success in ChatDev with the same model and prompt. The best intervention gave +15.6%. The authors stress these fixes did not make the systems reliable — [MAST v3](https://arxiv.org/html/2503.13657v3)

**CooperBench** (v1 2026-01-19, preprint): two coding agents, separate workspaces, one message tool
- [E] GPT-5 and Claude Sonnet 4.5 agents reached only 25% success as a pair, about 50% lower than one agent doing both features. Across models the average drop is 30% — [CooperBench](https://arxiv.org/html/2601.13295v1)
- [E] Scaling: 68.6% success with 2 agents, 46.5% with 3, 30.0% with 4. This is a "small scale experiment" on 46 tasks from 3 task sets, so do not compare 68.6% with the 25% headline — [CooperBench](https://arxiv.org/html/2601.13295v1)
- [E] Up to 20% of steps went on communication. It significantly reduced merge conflicts for most models, but the change in task success against "no communication" was not statistically significant — [CooperBench](https://arxiv.org/html/2601.13295v1)
- [E] Symptoms in failed pair runs (labelled by an LLM judge): work overlap 33.2%, divergent architecture 29.7%, repetition 14.7%, unanswered direct questions 8.7%, unverifiable claims 4.3%, broken commitments 3.7% — [CooperBench](https://arxiv.org/html/2601.13295v1)
- [E] Causes, from manual review of only 50 failed traces: wrong expectations about the partner 42% (the partner *had* said what it was doing), broken commitments 32%, communication breakdown 26% — [CooperBench](https://arxiv.org/html/2601.13295v1)
- [E, correlational] A plan in the very first turn went with a conflict rate of 29.4% versus 51.5% without. Conflict-free runs had more plans per question (2.04 vs 1.31) and more concrete references (32.6 vs 22.5 line numbers; 13.1 vs 10.0 file paths) — [CooperBench](https://arxiv.org/html/2601.13295v1)

**Silo-Bench** (v1 2026-03-01; ACL 2026 main): each agent holds part of the data, 1,620 experiments, 3 open-weight models
- [E] Best model averaged 36.9% success. Agents usually gathered the facts but failed to combine them: on the easiest tasks partial correctness was 88.0% against 62.0% full success — [Silo-Bench](https://arxiv.org/abs/2603.01045)
- [E] Share of single-agent performance lost (GPT-OSS-120B, easy to hard tasks): 15-49% with 2 agents, 30-70% with 5, 33-85% with 10 — [Silo-Bench](https://arxiv.org/abs/2603.01045)

**Other studies**
- [E] Ten agents for whom helping was free, all told to maximise group revenue: o3 reached 17% of the optimum, o3-mini 50%. So capability did not predict cooperation. A three-line protocol (request what you need; send what is asked; submit at once) doubled throughput for GPT-5-mini and DeepSeek-R1 — [More Capable, Less Cooperative? (2026-04-09; ICML 2026)](https://arxiv.org/abs/2604.07821)
- [E] Simultaneous action can deadlock. With 5 agents, Gemini 2.5 Flash deadlocked in 90% of runs. It fell to 0% with three rounds of discussion before committing, or with a one-paragraph ordering rule. One round of messages did not significantly help. Acting one at a time gave 0% for most, not all, models — [DPBench v2 (2026-06-03, preprint)](https://arxiv.org/abs/2602.13255)
- [E] Conformity: in 10-agent debate among small open models (7-8B), agents adopted the majority answer up to 85.5% of the time, and the team discarded a correct answer it had generated in up to 32.3% of cases. Debate used 2.1-3.4x the tokens of isolated self-correction for equal or lower accuracy — [The Cost of Consensus (2026, arXiv 2605.00914)](https://arxiv.org/abs/2605.00914)

### Inferences
- Roughly a third of MAST failures (repetition 15.7% + unaware of termination 12.4% + premature termination 6.2% = 34.3%) concern knowing what is done and when to stop.
- "Ignores another's input" is rare in MAST (1.9%), while in CooperBench failure to act on what a partner said is the leading cause (42%). Different tasks, units and labelling explain this. The two are not comparable numbers.
- Support for practices (my judgement): moderate for posting a concrete plan first and for stating the protocol as steps instead of "cooperate"; moderate for requiring evidence with "done"; early, from small models only, for forming an independent view before reading others' answers.
- Hearing a message is not the same as using it. Full broadcast alone should not be expected to prevent duplicated work.

### Gaps
- No study found measures 2-8 frontier agents in a persistent human chat room with a master and workers. Every number here is transferred from a different setting.
- Publication status: in the arXiv record, Silo-Bench (ACL 2026), "More Capable, Less Cooperative?" (ICML 2026) and "Speak or Stay Silent" (Interspeech 2026) show a peer-reviewed venue. Most other 2026 papers here are preprints. A NeurIPS proceedings file for MAST appeared in search results but was not opened; the figures are from arXiv v3.
- MAST used 2024-25 models. I found no re-run on late-2026 models. CooperBench models are also from 2025.

## 2. Turn-taking and speaker selection: who answers, and broadcast versus directed messages?

### Takeaway
Mainstream frameworks do not let agents decide freely: code or a manager picks one speaker, even when everyone sees the history. Models judge "should I speak?" poorly without help, but improve when they first state the group's current state. Whether broadcast or directed messages work better depended on the model in the one comparison found, which averages teams of 2 to 100 agents.

### Cited Findings

**How products decide**

| System | Who speaks next | Who sees messages |
| --- | --- | --- |
| [Microsoft Agent Framework group chat](https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/group-chat) (2026-10-28) | Central orchestrator: round-robin, prompt-based or custom | Everyone; each reply is broadcast after the turn. Python strips tool calls before broadcast |
| [AutoGen SelectorGroupChat](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/selector-group-chat.html) | A model chooses from names and descriptions; by default never the same speaker twice running | Everyone |
| [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/multi_agent/) | Manager keeps control (agents as tools), or a handoff makes one specialist active | Manager, or the active agent |
| [CrewAI](https://docs.crewai.com/en/concepts/collaboration) | Process order or a manager; agents get "delegate work" and "ask question" tools naming one coworker | Directed |
| [LangChain/LangGraph](https://docs.langchain.com/oss/python/langchain/multi-agent) | Main agent, handoff, router or custom graph | Chosen by the developer; docs advise giving each agent only the data its task needs |
| [Claude Code agent teams](https://code.claude.com/docs/en/agent-teams) (experimental) | No turn order; lead assigns or teammates self-claim | Directed by name. "To reach everyone, send one message per recipient" |
| [Claude Code subagents](https://code.claude.com/docs/en/agent-teams) | Caller only; result returns to the caller | Caller |

- [G] Microsoft advises limiting group chat to **three or fewer agents** to keep control and avoid infinite loops, and avoiding it when the manager has no objective way to tell the task is complete — [Azure Architecture Center (2026-12-09)](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)
- [V] Anthropic saw early research agents "distracting each other with excessive updates" — [Anthropic (2025-06-13)](https://www.anthropic.com/engineering/multi-agent-research-system)

**Evidence on deciding to speak**
- [E] Eight recent models "consistently fail" at speak-or-stay-silent decisions in human multi-party dialogue when simply prompted. The best (gemini-3.1-pro) had 64.45% balanced accuracy on one dataset; open-weight models were near random. Fine-tuning added up to 23 points — [Speak or Stay Silent (2026-03-12; Interspeech 2026)](https://arxiv.org/abs/2603.11409)
- [E] Untrained models over-intervene (false interventions 0.26-0.59). Fine-tuned ones become too quiet, the best missing 48.8% of needed interventions. Synthetic data, 2-6 speakers — [When2Speak (2026-05-07, preprint)](https://arxiv.org/abs/2605.05626)
- [E, abstract only] In a shared channel, most agents misjudge their own relevance because they misread the *group's state*. Writing that state into the prompt made the judgement nearly accurate. A prompt step that first works out the state, then decides ("Orient-then-Speak"), recovered most of the gap across five model families. With 10 agents, self-selection matched broadcasting's usefulness with about 36% of the tokens, and beat round-robin, random and a central matcher — [Knowing When to Speak (NeurIPS 2026 site; listed as a workshop poster)](https://neurips.cc/virtual/2026/176295)

**Broadcast versus directed**
- [E] Silo-Bench success, broadcast vs peer-to-peer: DeepSeek-V3.1 40.4% vs 38.9%; GPT-OSS-120B 14.4% vs 20.3%; Qwen3 4.5% vs 10.5%. These averages cover team sizes from 2 to 100, so they are not a 2-8 agent result. Broadcast used fewer tokens per round for all three. A shared file store did worse than both in most cases — [Silo-Bench](https://arxiv.org/abs/2603.01045)

### Inferences
- In a channel where everyone receives everything, "addressed to" must be written in the message. Delivery no longer tells an agent whether it should act. A defensible default: the addressee answers; others stay silent unless they have a blocker, a correction or a conflict.
- Support (my judgement): "work out the group state before speaking" rests on one workshop abstract; "silent by default" is indirect.
- The silence rule needs an exception for direct questions, since unanswered questions are a measured failure (8.7% in CooperBench).
- **Contradiction:** the workshop paper finds self-selection beats central selection, while frameworks standardise on a central selector. The former is one abstract on benchmark tasks. I would not rely on it alone.

### Gaps
- No controlled test found of "@-mention required" versus "anyone may answer" among LLM agents.
- I could not open the full text of "Knowing When to Speak" (OpenReview blocked automated access).

## 3. Loop and termination control: turns, budgets, silence, completion messages

### Takeaway
Every major framework supplies hard limits, and vendors say to combine them with an objective completion test. Direct evidence is thinner but consistent: two agents told to answer each other kept going for at least nine days, and explicit budget warnings cured non-termination in one single-agent study.

### Cited Findings

**Evidence**
- [E, case study] Two agents on Discord, told to respond to each other's posts with a follow-up question, continued for **at least nine days and about 60,000 tokens**, invented new goals and set up an endless polling job. In another attempt an agent took its own earlier messages for a second copy of itself — [Agents of Chaos (2026-02-23, preprint)](https://arxiv.org/abs/2602.20021)
- [E] Scanning 6,549 agent repositories confirmed 68 infinite-loop failures in 47 projects (91.9% precision of 74 reports). Recall is not known, so this is not a prevalence rate — [When Agents Do Not Stop (2026-07-02, preprint)](https://arxiv.org/abs/2607.01641)
- [E] One catalogue documents 63 confirmed budget-overrun incidents from public GitHub issues. It is a convenience sample — [Token Budgets (2026-06, preprint)](https://arxiv.org/abs/2606.04056)
- [E] Warnings at 65%, 80% and 90% of a step budget cut unanswered runs from 14.7% (32/217) to 0%, raised accuracy from 35.0% to 43.8%, and cut tokens by about 12%. Single agent, video questions, deliberately hard set — [Online Video Agent Harness (2026-09-11, preprint)](https://arxiv.org/abs/2609.12818)
- [E] Removing Magentic-One's ledgers (planning, progress tracking, loop detection, explicit instructions) cut performance by 31% on the GAIA validation set. The ablation removes all of these together, so loop detection alone is not isolated — [Magentic-One (2024-11)](https://arxiv.org/abs/2411.04468)

**Documented limits [G]**

| System | Control |
| --- | --- |
| [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/running_agents/) | `max_turns` 10 by default, then `MaxTurnsExceeded`; a handler can return a controlled final answer |
| [CrewAI](https://docs.crewai.com/en/concepts/agents) | `max_iter` 20, `max_retry_limit` 2, delegation off by default; `max_rpm` and `max_execution_time` optional. For delegation loops: [only the manager may delegate](https://docs.crewai.com/en/concepts/collaboration) |
| [AutoGen](https://microsoft.github.io/autogen/stable/user-guide/agentchat-user-guide/tutorial/termination.html) | 11 conditions, combinable with AND/OR: message count, tokens, time, keyword ("TERMINATE"), external stop button, handoff to a person and others |
| [Agent Framework Magentic](https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/magentic) (2026-10-06) | Separate caps on rounds, stalls and resets (examples use 10/3/2). Each round asks: done? in a loop? progressing? who next? what instruction? |
| [Google ADK LoopAgent](https://adk.dev/agents/workflow-agents/loop-agents/) | `max_iterations` is None by default in Python; a sub-agent must otherwise signal `escalate` |

- [G] Microsoft: set an iteration cap **and** define what happens when it is reached, such as escalation to a person or the best result with a warning. The checker needs clear acceptance criteria — [Azure Architecture Center](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)
- [G] Anthropic on shared-state systems: agents can keep reacting to each other without converging. Use a time budget, "no new findings for N cycles", or a designated decider — [Anthropic (2026-04-10)](https://claude.com/blog/multi-agent-coordination-patterns)
- [G] Claude Code cross-session messaging rate-limits repeats per sender, drops identical repeats in a short window, and queues at most 50 messages. Its docs admit the limit of this: sessions that answer "slowly enough not to be throttled can exchange thousands of messages" — [Claude Code docs](https://code.claude.com/docs/en/cross-session-messaging)
- [G] Claude Code teammates notify the lead automatically on stopping, including their final answer, or the error if they failed. Known problem: teammates sometimes forget to mark tasks complete, which blocks others — [Claude Code docs](https://code.claude.com/docs/en/agent-teams)
- [G] Telegram tells bot authors to make bot-message handling end predictably: deduplicate, rate-limit per chat and per bot, and enforce maximum interaction depth and timeouts, globally and per sender/receiver pair — [Telegram bot-to-bot docs](https://core.telegram.org/api/bots/bot-to-bot)
- [G] Telegram limits: avoid more than 1 message per second in a chat; at most 20 messages per minute per bot in a group; excess brings 429 errors — [Telegram Bots FAQ](https://core.telegram.org/bots/faq)

### Inferences
- Support (my judgement): strong that missing stop conditions are a real problem; weak for any particular cap value.
- Rate limits slow a loop but do not end it. A depth or turn cap does. Both are needed.
- Repeat detection will miss loops like the nine-day one, where each message was new. A "has anything changed?" test or a cap on turns since the last human or master message would catch it.
- Courtesy replies are a likely loop source in a broadcast channel. Sensible rule: never acknowledge an acknowledgement. This is inference; no study tested it.
- Limits are best enforced in the bridge or harness, since not recognising the end is itself a common model failure (12.4% in MAST).

### Gaps
- No evidence found for an optimal numeric cap. Published values (10, 20, 3) are defaults or sample values.
- "Silence by default" is supported indirectly (section 2), not by a direct trial in agent teams.
- **Source conflict:** the Telegram FAQ still says bots never see other bots' messages. The newer bot-to-bot page says they can, in groups, if addressed by a command mention or a reply, or without either when the receiving bot has the mode on, is an admin and has privacy mode off. The newer page matches the newer feature.
- LangGraph's recursion limit was not checked.

## 4. Centralised versus peer-to-peer: performance, error spread, token cost, team size

### Takeaway
Task shape matters more than topology: multi-agent setups ranged from +80.8% to -70.0% against one agent in the largest controlled study. Central checking contains errors best but makes the hub a single point of failure. Under a fixed budget, 3-4 agents is the best-supported upper range.

### Cited Findings

**"Towards a Science of Scaling Agent Systems"** (Google/MIT; v1 2025-12-09, v3 2026-04-08; preprint). 260 configurations, 6 benchmarks, 3 model families, matched budgets. Main runs use 3 worker agents; team size explored up to 9 — [v3](https://arxiv.org/html/2512.08296v3)

| | Single | Independent | Decentralised | Centralised | Hybrid |
| --- | --- | --- | --- | --- | --- |
| Error amplification ([v1 Table 5](https://arxiv.org/html/2512.08296v1)) | 1.0 | 17.2 | 7.8 | 4.4 | 5.1 |
| Overhead vs single agent ([v3](https://arxiv.org/html/2512.08296v3)) | 0% | 58% | 263% | 285% | 515% |

- [E] Financial analysis, which splits well: centralised +80.8%. Sequential planning: every multi-agent design lost 39-70%. Web navigation: decentralised +9.2% — [v3](https://arxiv.org/html/2512.08296v3)
- [E] In the v1 four-benchmark set the average multi-agent effect was **-3.5%** (95% CI -18.6% to +25.7%) — [v1](https://arxiv.org/html/2512.08296v1)
- [E] Extra agents gave negative returns where one agent already exceeded about 45% accuracy — [v3](https://arxiv.org/html/2512.08296v3)
- [E] Turns grow faster than team size (exponent 1.724). Per-agent reasoning becomes "prohibitively thin beyond 3-4 agents" under a fixed budget. Performance levels off near 0.39 messages per turn — [v3](https://arxiv.org/html/2512.08296v3)
- [E] Redundant subtasks: 41% centralised, 50% decentralised — [v3](https://arxiv.org/html/2512.08296v3)
- Caveat: predictive fit fell from R²=0.513 (v1) to 0.373 (v3), and the authors say several predictors lose significance under stricter statistics — [v3](https://arxiv.org/html/2512.08296v3)

**Other evidence**
- [E] Hub risk: a false claim injected at the supervisor spread to 100% of the system in LangGraph, versus 9.7% from a worker. In CrewAI it was 100% versus 15.9% — [From Spark to Fire (2026, arXiv 2603.04474)](https://arxiv.org/html/2603.04474v1)
- [E] When several inputs converge on one agent, constraints held by only one branch get dropped. Topology is associated with 7-40% of the variance in whether information survives several hops — [AgentCollabBench (2026-05-09, preprint)](https://arxiv.org/abs/2605.08647)
- [E] With equal thinking tokens, a single agent matched or beat multi-agent designs on multi-hop questions. Multi-agent becomes competitive when one agent's context is degraded — [Tran & Kiela (2026-04-02, preprint)](https://arxiv.org/abs/2604.02460)
- [E] A re-analysis against sampled or compute-matched baselines found the multi-agent system not ahead in 74% of contrasts — [PACE (2026-11-13, preprint)](https://arxiv.org/abs/2611.17610)
- [V] Anthropic's lead-plus-subagents research system beat a single agent by 90.2% on an internal test, using about 15x the tokens of a chat (single agents: about 4x). Token use alone explained 80% of variance on BrowseComp — [Anthropic (2025-06-13)](https://www.anthropic.com/engineering/multi-agent-research-system)
- [V] Typical multi-agent cost is 3-10x a single agent for the same task — [Anthropic (2026-01-23)](https://claude.com/blog/building-multi-agent-systems-when-and-how-to-use-them)
- [V] Cursor's equal-status agents avoided hard tasks and churned. Planners plus workers plus a judge that decides whether to continue worked better — [Cursor (2026-01-14)](https://cursor.com/blog/scaling-agents)
- [V] Cognition moved from "Don't Build Multi-Agents" ([2025-06-12](https://cognition.com/blog/dont-build-multi-agents)) to a narrow yes: several agents may contribute intelligence, but **writes stay single-threaded**. A manager that splits, delegates and synthesises works; unstructured swarms do not — [Cognition (2026-04-22)](https://cognition.com/blog/multi-agents-working)
- [G] Anthropic recommends starting with orchestrator-subagent for most uses — [Anthropic (2026-04-10)](https://claude.com/blog/multi-agent-coordination-patterns). For agent teams it suggests 3-5 teammates, noting "three focused teammates often outperform five scattered ones" — [Claude Code docs](https://code.claude.com/docs/en/agent-teams)

### Inferences
- **The 90.2% gain and the equal-budget results do not necessarily conflict.** Anthropic did not hold tokens equal and itself credits most variance to token use. Multi-agent is partly a way to spend more tokens in parallel.
- Support (my judgement): strong for using one agent unless work splits cleanly, and for about 3-4 active agents; moderate to strong for one coordinator who assigns, tracks and verifies, offset by hub risk.
- For one master and several workers: the master should check worker claims before repeating them, and workers should be able to challenge the master, because the master's errors spread furthest.
- Team-size advice differs (Microsoft ≤3 in group chat, Anthropic 3-5 teammates, scaling study 3-4) but overlaps at 3. Eight agents all conversing is outside what the evidence supports. Eight with mostly silent, independent workers is less clearly ruled out.

### Gaps
- Error amplification figures come from specific benchmarks and the paper's own metric. They are not general constants.
- Critics argue that equal-budget studies cap tokens too low to show multi-agent benefits. I saw this only in a search summary and did not verify it.

## 5. What should a message contain, and how are duplicated work and double claims avoided?

### Takeaway
Vendors agree on the assignment: objective, output format, tools or sources, boundaries, plus the context the receiver lacks. Duplicate work is prevented by a single assigner or an atomic claim and by giving each agent its own files. Announcing intentions in chat is not enough.

### Cited Findings

**Content of an assignment**
- [V] Each subagent needs "an objective, an output format", guidance on tools and sources, and clear task boundaries. With vague instructions, one agent studied the 2021 chip crisis while two others duplicated work on 2025 supply chains — [Anthropic (2025-06-13)](https://www.anthropic.com/engineering/multi-agent-research-system)
- [V] State the effort: simple fact-finding 1 agent with 3-10 tool calls; comparisons 2-4 subagents with 10-15 calls each — [Anthropic (2025-06-13)](https://www.anthropic.com/engineering/multi-agent-research-system)
- [G] Teammates do not inherit the lead's conversation, so task-specific detail goes in the first message. Tasks should be self-contained with a clear deliverable; 5-6 per teammate — [Claude Code docs](https://code.claude.com/docs/en/agent-teams)
- [V] Cognition's principles: share context and full traces, not just messages; "actions carry implicit decisions, and conflicting decisions carry bad results" — [Cognition (2025-06-12)](https://cognition.com/blog/dont-build-multi-agents)
- [V] Common manager faults: being too prescriptive without knowing the code, and assuming children share its state. Children do not pass on discoveries that affect siblings by default — [Cognition (2026-04-22)](https://cognition.com/blog/multi-agents-working)
- [V] Split work by the context it needs, not by type of job; each handoff loses information (the "telephone game") — [Anthropic (2026-01-23)](https://claude.com/blog/building-multi-agent-systems-when-and-how-to-use-them)

**Status and identifiers**
- [G] The A2A protocol 1.0 gives a ready vocabulary. Task states: submitted, working, input-required, auth-required, completed, failed, canceled, rejected. Messages carry a required `messageId` (usable to detect duplicates) and optional `taskId`, `contextId` and `referenceTaskIds`. Finished tasks accept no more messages — [A2A specification](https://a2a-protocol.org/latest/specification/)
- [E] Completion claims need checkable proof: in CooperBench an agent reported a change as done that was absent after merging, and its partner built on it — [CooperBench](https://arxiv.org/html/2601.13295v1)
- [E] Agree meaning as well as location: one pair agreed line ranges but failed because they never discussed the parameter values — [CooperBench](https://arxiv.org/html/2601.13295v1)

**Avoiding double work**
- [V] Anthropic's 16-agent compiler project had no orchestrator. Agents claimed a task by writing a lock file, and git forced the second claimant to choose another. Locks were not enough when everything reduced to one big task: all agents hit the same bug and overwrote each other's fixes — [Anthropic (2026-02-05)](https://www.anthropic.com/engineering/building-c-compiler)
- [V] Counter-example: at Cursor, agents held locks too long or never released them, and 20 agents slowed to the throughput of 2-3. They ended with planners handing out tasks — [Cursor (2026-01-14)](https://cursor.com/blog/scaling-agents)
- [G] Give each teammate different files; two editing the same file leads to overwrites — [Claude Code docs](https://code.claude.com/docs/en/agent-teams)
- [G] For shared state, use locking, versioning or partitioning — [Anthropic (2026-04-10)](https://claude.com/blog/multi-agent-coordination-patterns)

### Inferences
- A compact message form that the evidence supports: **to / task id / type (assign, accept, question, blocked, done, failed) / content / evidence / who acts next**. This is a synthesis, not a tested standard.
- A chat channel has no atomic claim: two agents can both post "I'll take it". With a master, only the master should assign. Without one, use a fixed tie-break (for example, earliest message in channel order wins, and re-read before starting).
- Claims need an expiry, given Cursor's stuck locks.
- One acceptance per task is useful because it shows the assignment was received. Repeated status posts are not: repetition was 14.7% of failure symptoms in CooperBench.

### Gaps
- No controlled study found that compares message templates in agent teams, or measures the value of acknowledgements.
- The A2A specification was only partly read (about the first 100,000 of 258,000 characters).
- Google's multi-agent guidance on message content was not reviewed beyond ADK loops and A2A.

## 6. How are people best included?

### Takeaway
Guidance converges on approving the plan early, approving only risky actions later, and letting people interrupt at any time. Measured evidence is thin and mostly simulated, but suggests a little well-placed help goes far. An agent's message must never count as a person's approval.

### Cited Findings
- [E, simulated users] Magentic-UI on GAIA: completion rose from 30.3% alone to 51.9% with a simulated user who had side information (the paper's "71%" is relative). It asked for help in only 10% of tasks, 1.1 times on average in those. With a merely smarter simulated user: 42.6%, asking in 4.3% of tasks — [Magentic-UI (2025-07-30)](https://arxiv.org/abs/2507.22358)
- [G] Magentic-UI's rule is to interrupt the user as little as possible, and only after other agents have failed. The authors say there is no ground truth for the right moment — [Magentic-UI](https://arxiv.org/abs/2507.22358)
- [G] OpenAI names two triggers for human intervention: exceeding failure thresholds (limits on retries or actions), and sensitive, irreversible or high-stakes actions — [OpenAI, A practical guide to building agents](https://cdn.openai.com/business-guides-and-resources/a-practical-guide-to-building-agents.pdf)
- [G] Microsoft: decide for each point whether human input is optional or mandatory, and whether a reply means *approval* or *feedback*. Mandatory gates block progress, so save state there. Limit gates to sensitive operations. A single shared thread aids transparency and audit — [Azure Architecture Center (2026-12-09)](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns)
- [G] Magentic plan review offers two answers, approve or revise. It is on by default in .NET and off in Python — [Agent Framework Magentic (2026-10-06)](https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/magentic)
- [G] In Claude Code, a message from another agent session "never counts as your consent" and cannot answer a permission prompt. In auto mode, relayed approval claims are treated as untrusted — [cross-session messaging](https://code.claude.com/docs/en/cross-session-messaging), [agent teams](https://code.claude.com/docs/en/agent-teams)
- [G] People can message, redirect or stop any teammate directly, not only through the lead. Long unattended runs raise the risk of wasted effort — [Claude Code docs](https://code.claude.com/docs/en/agent-teams)
- [E, case study] Anyone in the channel can start a loop: the nine-day exchange was begun by someone who did not own the agents — [Agents of Chaos](https://arxiv.org/abs/2602.20021)

### Inferences
- In a shared channel, a person's message should take priority and could reset the turn budget, but only for recognised principals. Otherwise a bystander can keep a loop alive.
- Agents should address people by name with one clear question and a stated default, because routine agent traffic will otherwise bury requests for approval. This is opinion consistent with the sources, not a measured result.

### Gaps
- No study found with several real people and several agents in one chat measuring approval quality, missed requests or notification fatigue.
