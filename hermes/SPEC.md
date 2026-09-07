# Hermes Cog Specification

Version 1.1.0 — for Red-DiscordBot 3.5+ (Python 3.11)

## 1. Overview

`hermes` is a Red-DiscordBot cog that bridges a Discord text channel to a [Hermes agent](https://hermes-agent.nousresearch.com/) gateway's API server. Members chat in the assigned channel; the cog forwards their messages to the gateway's OpenAI-compatible `/v1/responses` endpoint and posts the agent's reply back to Discord.

Conversation state is owned by the gateway: the cog only stores a conversation name per guild and relies on the gateway's named-conversations feature for continuity.

### Goals

1. **Simple setup** — one URL and one key globally, one channel and one toggle per guild.
2. **No client-side conversation state** — a single conversation identifier per guild; all history lives server-side.
3. **Predictable trigger behavior** — explicit modes (`all` / `mention`), no surprises.
4. **Graceful failure** — every error path produces a readable message in Discord.
5. **Testable** — pure helper functions for payload parsing and trigger logic, unit-tested without a live bot or gateway.

### Non-goals

- Multi-channel or multi-agent support per guild.
- Persisting message content or conversation transcripts locally.
- Streaming responses, tool-call surfacing, or attachments/images.
- Per-user DM conversations were added in 1.1.0; guild conversations remain shared per guild.

## 2. Requirements

### Functional

| ID | Requirement |
| --- | --- |
| FR-1 | The bot owner can configure a global API server URL and bearer key. |
| FR-2 | The owner can test the connection; the cog calls `GET /health` and reports the result. |
| FR-3 | A guild admin can assign exactly one text channel per guild to the agent. |
| FR-4 | A guild admin can enable or disable the agent per guild (disabled by default). |
| FR-5 | The agent can be triggered in one of two modes: `all` (every message) or `mention` (mentions/replies only). Default: `all`. |
| FR-6 | Messages are sent to `POST /v1/responses` with `model`, `input`, `conversation`, and `store: true`. |
| FR-7 | The reply is the concatenation of all `output_text`/`text` content parts of `message`-type output items (or the `output_text` shortcut field). |
| FR-8 | Replies are paginated at Discord's message limit before posting. |
| FR-9 | A guild admin can reset the conversation, producing a new conversation name. |
| FR-10 | Reassigning the channel resets the conversation. |
| FR-11 | The bot never responds to bots, DMs (unless the user opted in), messages in other channels, or command invocations. |
| FR-12 | In `mention` mode, the bot responds only to messages that mention the bot or reply to the bot's own messages. |
| FR-13 | Bot mentions (`<@id>`, `<@!id>`) are stripped from message text before it is sent to the gateway. |
| FR-14 | Requests within a channel are serialized (one in-flight request per channel); a typing indicator shows during processing. |
| FR-15 | A user can opt in to a personal agent conversation in their DMs with `[p]hermesdm toggle` (disabled by default). |
| FR-16 | Each user gets a private conversation named `discord-dm-{user_id}-{12 hex}`; the user can reset it with `[p]hermesdm reset`. |
| FR-17 | DM and guild conversations are fully independent, with separate per-user and per-guild settings. |

### Non-functional

| ID | Requirement |
| --- | --- |
| NFR-1 | HTTP timeout of 300 seconds per request. |
| NFR-2 | One shared aiohttp session per client, created lazily, closed on unload and on settings change. |
| NFR-3 | Pure functions (`extract_text`, `build_payload`, `should_respond`, `clean_bot_mentions`) are unit-testable without Discord or network access. |
| NFR-4 | No message content is persisted by the cog; only guild settings and a conversation identifier are stored in Red's Config. |

## 3. Configuration schema

### Global

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `url` | `str \| null` | `null` | API server base URL, stored without trailing slash |
| `key` | `str \| null` | `null` | Bearer token sent as `Authorization` header |

### Per-guild

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `channel` | `int \| null` | `null` | Assigned text channel ID |
| `enabled` | `bool` | `false` | Whether the agent responds |
| `mode` | `str` | `"all"` | Trigger mode: `all` or `mention` |
| `conversation` | `str \| null` | `null` | Current conversation name |

### Per-user

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `enabled` | `bool` | `false` | Whether the agent responds in the user's DMs |
| `conversation` | `str \| null` | `null` | Current DM conversation name |

Config identifier: `8941276531`.

## 4. Commands

### Owner commands — `[p]hermes api` (requires `is_owner`)

| Command | Effect |
| --- | --- |
| `hermes api url <url>` | Sets `url`, strips trailing slashes, resets the cached client |
| `hermes api key <key>` | Sets `key`, resets the cached client, deletes the invoking message |
| `hermes api test` | Calls `/health`; prints the JSON body on success or the error otherwise |

### Admin commands — `[p]hermes` (requires `admin_or_permissions(manage_channels=True)`, guild-only)

| Command | Effect |
| --- | --- |
| `hermes channel [#channel]` | Assigns the channel and resets the conversation; no argument unassigns |
| `hermes toggle` | Flips `enabled`; warns if enabled with no channel assigned |
| `hermes mode [all\|mention]` | Sets or shows the trigger mode; rejects other values |
| `hermes reset` | Generates a new conversation name |
| `hermes view` | Embed showing channel, enabled, mode, API URL, key-set status |

### User commands — `[p]hermesdm` (any user, works in DMs and guilds)

| Command | Effect |
| --- | --- |
| `hermesdm toggle` | Flips the user's DM `enabled` flag (default off) |
| `hermesdm reset` | Generates a new personal conversation name |
| `hermesdm view` | Embed showing the user's DM settings |

`[p]hermes` is a guild-only group; its guild-settings subcommands are admin-only. `[p]hermes api` (owner-only) works anywhere. `[p]hermesdm` is open to all users so they can opt in to DM conversations.

## 5. Message flow

```mermaid
sequenceDiagram
    participant U as User
    participant D as Discord
    participant C as Hermes cog
    participant G as Hermes gateway

    U->>D: message in assigned channel
    D->>C: on_message
    C->>C: filter (bot? DM? channel? enabled? command? mode?)
    C->>C: strip bot mentions
    C->>C: typing + per-channel lock
    C->>G: POST /v1/responses {model, input, conversation, store:true}
    G-->>C: response JSON
    C->>C: extract_text, pagify
    C->>D: reply pages
    D-->>U: agent reply
```

### Trigger rules (in order)

Guild messages:

1. Ignore if `message.author.bot`.
2. Route DMs to the DM flow; ignore guild messages with no channel assigned or channel mismatch.
3. Ignore if guild disabled.
4. Ignore if the message parses as a valid command (`ctx.valid`).
5. In `mention` mode, ignore unless the bot is mentioned or the message is a reply to the bot.
6. Ignore if, after stripping bot mentions, the content is empty.

Direct messages:

1. Ignore if `message.author.bot` or the message is not a DM.
2. Ignore if the user has not enabled DM conversations.
3. Ignore if the message parses as a valid command (`ctx.valid`).
4. Ignore if, after stripping bot mentions, the content is empty.

### Conversation naming

```
discord-{guild_id}-{12 hex chars}          # guild conversations
discord-dm-{user_id}-{12 hex chars}        # per-user DM conversations
```

Generated with `uuid4().hex[:12]`; a fresh name is created on first message if none exists, on `[p]hermes reset` / `[p]hermesdm reset`, and on channel reassignment. Guild and DM conversations are fully independent.

## 6. Module layout

```
hermes/
├── __init__.py            # setup(), end-user data statement
├── abc.py                 # CompositeMetaClass, MixinMeta (type hinting)
├── api.py                 # HermesClient, extract_text, build_payload, errors
├── hermes.py              # Hermes cog (composes mixins, config, get_reply/get_dm_reply)
├── listener.py            # HermesListener, should_respond, should_respond_dm, clean_bot_mentions
├── commands/
│   ├── __init__.py        # HermesCommands composite
│   ├── api_cmds.py        # owner-only [p]hermes api subgroup commands
│   └── guild_cmds.py      # admin [p]hermes group + user [p]hermesdm group
├── tests/                 # pytest suite (54 tests)
│   ├── test_api_utils.py
│   ├── test_api_client.py
│   ├── test_conversation.py
│   ├── test_dm_logic.py
│   └── test_trigger_logic.py
└── info.json              # repo metadata + end_user_data_statement
```

The cog follows the mixin composition pattern (`CompositeMetaClass = CogMeta + ABCMeta`): command groups, the listener, and the core cog each live in their own module and are combined into the final `Hermes` class.

## 7. Error handling

| Condition | Channel response |
| --- | --- |
| URL/key not set | "The Hermes API server is not configured yet..." with the setup commands |
| HTTP >= 400 from gateway | `Hermes API error: HTTP <status>[: <detail>]` |
| Request timeout (300s) | "The Hermes agent took too long to respond." |
| Connection failure | "Could not reach the Hermes API server: <error>" |
| Empty/blank reply | "*(The Hermes agent returned an empty response.)*" |

`HermesAPIError` messages include the `detail` or `message` field from the gateway's JSON error body when present.

## 8. Testing

Run with Red-DiscordBot installed (Python 3.11):

```
py -3.11 -m pytest hermes/tests
```

Coverage by module:

- `test_api_utils.py` — `extract_text` (official output format, shortcuts, malformed items) and `build_payload`.
- `test_api_client.py` — request method/URL/auth headers, error status handling (fake sessions).
- `test_conversation.py` — conversation name format, URL trailing-slash handling, error formatting.
- `test_dm_logic.py` — `should_respond_dm` matrix (bots, guild messages, enabled flag) and DM conversation naming.
- `test_trigger_logic.py` — `should_respond` matrix (bots, DMs, channels, modes, replies) and `clean_bot_mentions`.

## 9. End-user data statement

This cog stores per-guild settings (assigned channel, trigger mode, and a server-side conversation identifier) and per-user DM settings (an enabled flag and a server-side conversation identifier). No message content is persisted by the cog; messages are forwarded to the configured Hermes API server. Use the cog's commands to delete guild settings.
