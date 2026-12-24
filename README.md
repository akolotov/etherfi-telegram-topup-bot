# ether.fi Telegram Top-Up Bot

Telegram bot that monitors configured users and starts the top-up flow when a target account needs attention.

## Top-Up Flow

The Safe Wallet owns the funds on AAVEv3. When the target account balance is
low, the bot proposes a Safe transaction that withdraws funds from AAVEv3 and
sends them directly to the target account.

Users with `manual_top_up` configured can also open the Telegram menu button
at any time, choose a preset or custom amount in the Mini App, and confirm the
request back in the chat. The Mini App refreshes both the Optimism card balance
and the Safe's Arbitrum aUSDC balance. It never creates a transaction without
the separate, one-time Telegram confirmation.

```mermaid
sequenceDiagram
    participant Bot as Telegram bot
    participant Target as Target account
    participant Safe as Safe Wallet
    participant Aave as AAVEv3 Pool

    Bot->>Safe: Propose Safe transaction
    Note over Safe,Aave: Safe owns the AAVEv3 position

    Safe->>Aave: withdraw(asset, amount, targetAccount)
    Aave-->>Safe: Reduce Safe-owned AAVEv3 balance
    Aave-->>Target: Transfer withdrawn funds

    Note over Target: Receives funds, but does not own the AAVEv3 position
```

Proposed Safe transaction:

| Field | Value |
| --- | --- |
| From | Safe Wallet |
| To | AAVEv3 Pool |
| Method | `withdraw(asset, amount, targetAccount)` |
| Recipient | Target account |
| Effect | Funds leave the Safe-owned AAVEv3 position and are sent to the target account |

## Setup

Create and activate a Python 3.12 virtual environment, then install the project:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
```

Copy `.env.example` to `.env` and set `BOT_TOKEN`, `BLOCKSCOUT_PRO_API_KEY`,
and `SAFE_TRANSACTION_SERVICE_API_KEY`:

```bash
cp .env.example .env
```

Before filling in `.env`:

- Create the Telegram bot with [BotFather](https://t.me/BotFather) and set `BOT_TOKEN` to the token it provides.
- Create the Safe wallet in [Safe](https://app.safe.global/) with at least one signer/owner and one proposer for the bot. Configure the bot with the proposer's private key, not a signer private key.
- Get `BLOCKSCOUT_PRO_API_KEY` from the [Blockscout Developer Portal](https://dev.blockscout.com/).
- Get `SAFE_TRANSACTION_SERVICE_API_KEY` from the [Safe Developer Portal](https://developer.safe.global/). The bot uses this key for both Safe APIs. It checks proposers, submits top-up proposals, and reads their status through Safe Queue Service. It reads the Safe nonce and version through Safe Transaction Service and checks older proposals there if Queue Service returns `404`.

Configure allowed Telegram users in `data/config.json`. The bot only reacts to Telegram user IDs listed there. Set `tokens.main` to exactly one symbol-to-address pair on Optimism. Optionally add more stablecoins under `tokens.additional` using the same format (see `data/config.json.example`). The Mini App uses the configured symbols. Migrate existing configurations to this structure before starting the bot.

The bot normalizes each balance by its token decimals and adds them 1:1 for threshold checks and the Mini App card total. If any read fails, the total is unavailable. On confirmation of a low-balance prompt, the bot rechecks the total and requests `target_max_balance` minus the current main token balance. The resulting total can exceed that target. The Safe sends USDC regardless of the main token setting.

To find a Telegram user ID, have the user send `/start` to the bot before they
are added to `data/config.json`, then check the bot logs for
`telegram_user_id=...`. Put that numeric ID in `users[].telegram_user_id`. If
the user should receive admin error notifications, also use that ID for
`admin_telegram_user_id`.

If the bot is not running, send a message to the bot and inspect Telegram
updates directly:

```bash
curl "https://api.telegram.org/bot$BOT_TOKEN/getUpdates"
```

## Balance Check Interval

Balance checks read Optimism token balances through Blockscout PRO API on chain id `10`.
Use `balance_check_interval_seconds >= 60` for 1-3 users on the Blockscout Free tier.
For larger user counts, see [docs/balance-check-interval.md](docs/balance-check-interval.md).

## Run

External I/O runs on one asyncio lifecycle: `python-telegram-bot` handles both
Telegram ingress modes and Telegram API calls, while `httpx.AsyncClient`
handles Blockscout PRO and Safe Transaction Service requests. Safe signing and
private-key file reads are moved off the event-loop thread.

The default development runtime uses PTB polling:

```bash
.venv/bin/python -m etherfi_bot.runtime
```

Useful environment overrides:

- `CONFIG_PATH`: path to the JSON bot config, default `data/config.json`
- `STATE_DIR`: persisted FSM state directory, default `data/user_states`
- `INGRESS_MODE`: `polling` (development default) or `webhook`
- `MINI_APP_PUBLIC_URL`: HTTPS Mini App URL under the gateway's
  `/apps/<docker-alias>/...` route; required when any user has `manual_top_up`
- `LOG_LEVEL`: runtime log level, default `INFO`
- `BLOCKSCOUT_PRO_API_KEY`: Blockscout PRO API key, required for balance checks
- `BLOCKSCOUT_MAX_ATTEMPTS`: total attempts for a transient Blockscout request, default `3`
- `BLOCKSCOUT_RETRY_INITIAL_DELAY_SECONDS`: wait before the first retry, default `0.5`
- `BLOCKSCOUT_RETRY_BACKOFF_FACTOR`: multiplier for each subsequent retry delay, default `2`
- `BLOCKSCOUT_FALLBACK_COOLDOWN_SECONDS`: time to send calls directly to the
  fallback after a transient Blockscout failure, default `300`
- `OPTIMISM_RPC_FALLBACK_URL`: unauthenticated RPC used after transient Blockscout
  failures, default `https://mainnet.optimism.io`; set empty to disable
- `ARBITRUM_RPC_FALLBACK_URL`: unauthenticated RPC used after transient Blockscout
  failures, default `https://arb1.arbitrum.io/rpc`; set empty to disable

## Webhook through Tailscale Funnel

The shared Tailscale gateway on this machine already exposes the generic
`/hooks/<docker-alias>/...` route. The Compose service reads its network alias
from `WEBHOOK_DOCKER_ALIAS`; it must match the `<docker-alias>` segment in
`WEBHOOK_PATH`.

This deployment depends on the shared
[tailscale-funnel-gateway](https://github.com/akolotov/tailscale-funnel-gateway).
Deploy that gateway first: it creates the external `tailscale-ingress` Docker
network and publishes the Funnel hostname used by `WEBHOOK_PUBLIC_BASE_URL`.

Set the matching values in `.env` before deployment. `WEBHOOK_SECRET_TOKEN`
must be a new random 1-256 character value using only letters, digits,
underscores, and hyphens; it is sent to Telegram during `setWebhook` and the
receiver rejects requests that do not include it.

Generate a suitable secret with the project's virtualenv, then copy its output
to `WEBHOOK_SECRET_TOKEN`:

```sh
.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))'
```

```dotenv
WEBHOOK_PUBLIC_BASE_URL=https://<funnel-hostname>.<tailnet>.ts.net
WEBHOOK_DOCKER_ALIAS=<docker-alias>
WEBHOOK_PATH=/hooks/<docker-alias>/<webhook-endpoint>
MINI_APP_PUBLIC_URL=https://<funnel-hostname>.<tailnet>.ts.net/apps/<docker-alias>/topup
WEBHOOK_SECRET_TOKEN=<new-random-secret>
```

## Parallel production and test deployments

Run production and test from separate directories, each with its own `.env`,
`bot-state`, and Telegram bot token. The Compose file does not set a global
`container_name`, so Compose namespaces containers by project directory.

The shared Funnel needs a different network alias and matching path for every
deployment. For example, a test deployment can use:

```dotenv
BOT_TOKEN=<test-bot-token>
WEBHOOK_DOCKER_ALIAS=<test-docker-alias>
WEBHOOK_PATH=/hooks/<test-docker-alias>/<webhook-endpoint>
WEBHOOK_SECRET_TOKEN=<different-random-secret>
```

Production and test must use different aliases and paths. Telegram permits only
one webhook per bot token, so the test deployment must also use a different
`BOT_TOKEN`.

Start the gateway from its checkout first if its shared Docker network does not
yet exist. Then, from this repository's checkout, pull and recreate the bot
container. No host port is published.

```bash
# In the tailscale-funnel-gateway checkout:
docker compose up -d

# In this repository's checkout:
docker compose pull
docker compose up -d
docker compose logs -f etherfi-topup-bot
```

The bot uses `python-telegram-bot` for both polling and webhook ingress. In
webhook mode PTB starts its webhook server, registers `WEBHOOK_PATH` with
Telegram, validates the Telegram secret header, and processes one update at a
time.

## Docker

GitHub Actions publishes multi-platform images to GitHub Container Registry:

`ghcr.io/akolotov/etherfi-telegram-topup-bot`

Each push to `main` publishes the temporary `main` tag. Pushing a release tag
such as `v1.2.3` publishes `1.2.3`, `1.2`, `1`, and `latest`. Compose uses
`latest` by default and pulls it before startup.

To build and run the local source, use the shared local tag, set the matching
Compose variables in `.env`, and create the host state directory:

```bash
docker build -t etherfi-topup-bot:local .
mkdir -p bot-state
```

```dotenv
ETHERFI_TOPUP_BOT_IMAGE=etherfi-topup-bot:local
ETHERFI_TOPUP_BOT_PULL_POLICY=never
```

To test a published `main` image and retain that exact local copy after a
future `main` update, create a local snapshot tag:

```bash
docker pull ghcr.io/akolotov/etherfi-telegram-topup-bot:main
docker tag ghcr.io/akolotov/etherfi-telegram-topup-bot:main etherfi-topup-bot:main-snapshot
```

Then set `ETHERFI_TOPUP_BOT_IMAGE=etherfi-topup-bot:main-snapshot` and
`ETHERFI_TOPUP_BOT_PULL_POLICY=never` in `.env`.

Docker runtime files stay outside the image. Provide `.env`, `data/config.json`,
and one proposer private key file per configured user, for example
`.secrets/safe_proposer_private_key_1001` and
`.secrets/safe_proposer_private_key_1002`. In `data/config.json`, set each
`safe_proposer_key_file` to that user's Compose secret path:

```json
"safe_proposer_key_file": "/run/secrets/safe_proposer_private_key_1001"
```

`safe_proposer_key_file` must contain the private key for the Safe proposer
configured for the bot. Do not use a Safe signer/owner private key here: the
proposer can submit transactions for signer review, while signer keys can
authorize Safe execution. Keeping signer keys out of the bot limits the impact
of a bot host compromise.

For each additional user, add a matching service secret and top-level secret in
`docker-compose.yml`, then point that user's `safe_proposer_key_file` at
`/run/secrets/<secret_name>`.

The container runs as UID/GID `1000`; make `bot-state` writable by that user on
Linux hosts.

Run the bot with Compose:

```bash
docker compose up -d
docker compose logs -f etherfi-topup-bot
docker compose down
```

## Test

```bash
.venv/bin/python -m pytest -q
```
