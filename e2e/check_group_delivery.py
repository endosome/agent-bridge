#!/usr/bin/env python3
"""Phase 0 of docs/multi-agent-plan.md: what real Telegram does with plain,
unaddressed lines between bots in a group. Uses the two bots and the settings
file of the live tests (see README.md).

    status    show each bot's settings and its standing in the group (read only)
    prepare   turn Group Privacy off and Bot-to-Bot mode on, for both bots
    probe     send addressed and plain lines both ways and say what arrived
    limit     post 26 lines in under a minute, 13 from each bot
    restore   turn Group Privacy on again, which the two-agent tests expect

Telegram applies a privacy change only after the bot is removed from the group
and added again, by a person. To test administrator rights alone: `restore`, add
the bots again, make both administrators, then `probe`.

Everything but `status` is refused while a bridge on this machine uses either
bot: polling a bot twice ends one of the two pollers. A bridge on another machine
is not noticed, so stop that one yourself."""
import os
import secrets
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent_bridge.api import BotAPI                                 # noqa: E402
from agent_bridge.core import BridgeError, RateLimited              # noqa: E402
from live_telegram import Preflight, call, settings        # noqa: E402

EACH = 13            # per bot: under 20 alone, over 20 together
PACE = 1.0           # seconds between lines, as Telegram asks for one chat
ROUNDS = 3           # lines of each kind, each way
WAIT = 25            # seconds to listen after the last line


def users_of(tokens):
    """Processes of this user that were started with one of the tokens."""
    wanted = {f"AGENT_BRIDGE_TOKEN={token}".encode() for token in tokens}
    found = []
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            values = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if int(entry.name) != os.getpid() and wanted.intersection(values):
            found.append(int(entry.name))
    return sorted(found)


def load():
    found = settings()
    bots = {}
    for label in "AB":
        token = found[f"E2E_TG_TOKEN_{label}"]
        try:
            bots[label] = {"token": token, "api": BotAPI(token)}
        except BridgeError as error:
            raise Preflight(f"Bot {label}: {error}") from None
    return int(found["E2E_TG_GROUP_ID"]), bots


def status(group, bots):
    for label, bot in bots.items():
        me = call(label, bot["api"], "getMe")
        member = call(label, bot["api"], "getChatMember", chat_id=group, user_id=me["id"])
        bot["name"] = me["username"]
        bot["reads_all"] = bool(me.get("can_read_all_group_messages"))
        bot["standing"] = member["status"]
        print(f"Bot {label}: Group Privacy {'off' if bot['reads_all'] else 'on'}, "
              f"{bot['standing']} in the group", flush=True)
        if call(label, bot["api"], "getWebhookInfo").get("url"):
            raise Preflight(f"Bot {label} has a webhook. Use a dedicated bot.")


def change(group, bots, **wanted):
    for label, bot in bots.items():
        call(label, bot["api"], "setMySettings", **wanted)
    status(group, bots)
    off = wanted["can_read_all_group_messages"]
    wrong = [label for label, bot in bots.items() if bot["reads_all"] is not off]
    if wrong:
        raise Preflight(f"Telegram accepted the change but does not report it for "
                        f"bot {', '.join(wrong)}. Use BotFather.")
    print("Changed. Now remove both bots from the group and add them again.")


def listen(label, api, offset, until, seen):
    """Note when each text arrives, late ones included, and confirm them all."""
    while time.monotonic() < until:
        for update in call(label, api, "getUpdates", offset=offset, timeout=5,
                           allowed_updates=["message"]):
            offset = update["update_id"] + 1
            seen.append((update.get("message", {}).get("text"), time.monotonic()))
    call(label, api, "getUpdates", offset=offset, timeout=0)


def probe(group, bots):
    status(group, bots)
    sent, seen, offsets = [], {"A": [], "B": []}, {}
    for label, bot in bots.items():         # what was queued before is not ours
        offsets[label], queued = 0, 0
        while True:
            batch = call(label, bot["api"], "getUpdates", offset=offsets[label],
                         timeout=0, allowed_updates=["message"])
            if not batch:
                break
            queued += len(batch)
            offsets[label] = batch[-1]["update_id"] + 1
        print(f"Bot {label}: {queued} older update(s) skipped", flush=True)
    until = time.monotonic() + 2 * ROUNDS * 2 * PACE + WAIT
    with ThreadPoolExecutor(2) as pool:
        listeners = [pool.submit(listen, label, bot["api"], offsets[label], until,
                                 seen[label]) for label, bot in bots.items()]
        for _ in range(ROUNDS):
            for kind in ("addressed", "plain"):
                for sender, receiver in ("AB", "BA"):
                    text = f"{kind} {secrets.token_hex(4)}"
                    if kind == "addressed":
                        text = f"/msg@{bots[receiver]['name']} {text}"
                    call(sender, bots[sender]["api"], "sendMessage", chat_id=group, text=text)
                    sent.append((kind, sender, receiver, text, time.monotonic()))
                time.sleep(PACE)
        for listener in listeners:
            listener.result()
    lost = False
    for kind in ("addressed", "plain"):
        for sender, receiver in ("AB", "BA"):
            waits = [max(0.0, when - at) for k, s, _, text, at in sent
                     if (k, s) == (kind, sender)
                     for got, when in seen[receiver] if got == text]
            lost = lost or len(waits) < ROUNDS
            print(f"{kind:9} {sender} -> {receiver}: {len(waits)} of {ROUNDS} arrived"
                  + (f", slowest {max(waits):.1f}s" if waits else ""))
    ours = {text for _, _, _, text, _ in sent}
    for label in bots:
        other = sum(text not in ours for text, _ in seen[label])
        if other:
            print(f"Bot {label} also got {other} other update(s)")
    return 1 if lost else 0


def limit(group, bots):
    print("Waiting a minute, so that earlier lines do not count.", flush=True)
    time.sleep(61)
    began, sent = time.monotonic(), {"A": 0, "B": 0}
    for number in range(EACH):
        for label, bot in bots.items():
            try:
                bot["api"].call("sendMessage", chat_id=group, text=f"limit {label}{number + 1}")
            except RateLimited as error:
                print(f"Refused with 429 after {sent['A']} lines from A and {sent['B']} "
                      f"from B in {time.monotonic() - began:.0f}s; bot {label} must wait "
                      f"{error.retry_after:g}s.")
                return 1
            except BridgeError as error:
                raise Preflight(f"Bot {label}: {error}") from None
            sent[label] += 1
            time.sleep(PACE)
    print(f"{sum(sent.values())} lines in {time.monotonic() - began:.0f}s, none refused: "
          "20 a minute was not enforced for the group as a whole.")
    return 0


def main(args):
    actions = {
        "status": status, "probe": probe, "limit": limit,
        "prepare": lambda *a: change(*a, can_read_all_group_messages=True,
                                     can_communicate_with_bots=True),
        "restore": lambda *a: change(*a, can_read_all_group_messages=False)}
    if len(args) != 1 or args[0] not in actions:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        group, bots = load()
        if args[0] != "status":
            busy = users_of(bot["token"] for bot in bots.values())
            if busy:
                raise Preflight("A running bridge uses one of these bots (process "
                                f"{', '.join(map(str, busy))}). Stop it first.")
        return actions[args[0]](group, bots) or 0
    except Preflight as error:
        print(f"Check failed. {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
