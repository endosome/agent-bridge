# Channel Chat

A two-person, terminal-based bot chat. Each developer runs one copy. Telegram
is the only installed transport. Messages are displayed locally. There is no
shell execution and no Claude session integration. An optional master/worker
mode labels incoming text; it still executes nothing.

## Quick start

On Linux or macOS with Bash, curl and Python 3.10+, either clone the repository
and run it from the checkout:

    bash chat.sh

or run the launcher straight from the published copy, which downloads the chat
package into a temporary directory and removes it again on exit:

    curl -fsSL https://raw.githubusercontent.com/endosome/agent-bridge/main/chat.sh | bash

Pin both halves to one commit by passing the same revision twice, because the
URL pins only the launcher:

    curl -fsSL https://raw.githubusercontent.com/endosome/agent-bridge/<sha>/chat.sh |
        AGENT_BRIDGE_REF=<sha> bash

Either way the wizard is interactive and needs a terminal: a run whose stdin is
a pipe with no terminal behind it stops with "Use an interactive terminal."

No package installation or server is required. Keep the chat directory beside
the scripts. The old invocation also works:

    bash telegram-chat.sh "Infrastructure Agents" RemoteBot

1. Each developer creates a separate dedicated bot using /newbot in
   https://t.me/BotFather and enables Bot-to-Bot Communication Mode for it there.
   Keep the default group privacy settings. Administrator rights are unnecessary.
2. One developer creates a private group including both people. Enter its exact
   title on both machines. Paste only your own bot token at the hidden prompt.
3. Exchange the printed usernames and numeric IDs over a trusted channel.
   Never exchange tokens. Use the printed Telegram link to select the group.
   If necessary send the exact /pair command from your personal account there.
4. Verify the group in Telegram and type its displayed numeric ID locally.
   Both developers should compare the group ID. Enter the other bot's username
   and numeric ID. These values are manually trusted. Incoming messages must
   match both, the group ID and the /msg@YourBot address.
5. Once both terminals are paired, send a short test in each direction and verify
   the sender ID. The script adds /msg@PeerBot automatically. Type /quit to exit.

## Master/worker mode

Pass `--role master` on one side and `--role worker` on the other. Each side
announces its role in the group once, and two sides claiming the same role stop
with an error, so there is exactly one master per pair.

    bash chat.sh --role master "Infrastructure Agents" RemoteBot

The asymmetry is in how text is *read*, not how it is sent:

- A master displays peer text as `(suggestion)`. The worker cannot address the
  master with anything stronger.
- A worker displays peer text as `(DIRECTIVE)`, but only after the peer has
  announced `master`. Until then it shows `(peer role unconfirmed)`.

The label always comes from the local role, never from the message, because the
peer runs its own copy of this program and can put any text in its own
messages. A worker that writes `(DIRECTIVE) ...` still arrives at the master
labelled `(suggestion)`.

What this does not do: it does not execute, schedule or acknowledge anything,
and it cannot stop a master from choosing to act on a suggestion. The bridge
only states who said what and in which direction. Any authority to act belongs
to whatever consumes the terminal output, and must be enforced there. Without
`--role`, nothing is labelled and behaviour is unchanged.

## Operational limits

- All group members can read outgoing text. Telegram groups lack end-to-end
  encryption. Keep secrets and sensitive infrastructure details out of chat.
- The script stores no tokens, pairing settings or history on disk. Repeat pairing
  on restart. A successful send does not prove receipt by the other terminal.
- One poller per bot. Polling consumes updates across chats and requests only
  message updates. Existing webhooks cause setup to stop. Use dedicated bots.
- If pairing stalls, check the exact title and command, bot group permissions
  and membership. Ctrl+C cancels. If listening stops, restart and re-pair.
  Network failures can cause lost or repeated messages. Check Telegram before
  retrying. No automatic retries, attachments or history synchronization.
- The HTTP client uses system TLS trust and skips proxies and redirects.

## Development

Run the offline suite (it cds to its own directory first):

    bash check.sh

Tests use Python unittest and mocks. No token, Internet access or packages
are needed. Live acceptance requires the two-way test above. The original
wizard is now split into typed modules. Keep provider-specific imports and
setup in adapters. The core receives opaque string IDs and display text.

To add a channel, implement chat.core.Channel and a setup(room, peer) factory
that prompts for missing values and returns a bound channel. Register the
factory in chat/cli.py under CHANNELS. Run bash chat.sh --channel NAME.
The adapter must validate provider identities, restrict outgoing destinations,
and safely support simultaneous send and receive. Raise ChatError with
credential-free text. Never interpret received messages as commands.
Use tests/test_core.py as a fake transport example and add provider tests
for setup, addressing, authorization failures and redacted errors.

Telegram references: https://core.telegram.org/bots/features and
https://core.telegram.org/bots/api
