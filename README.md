# AI Org Orchestrator

Русская инструкция: [README_RU.md](README_RU.md).

Telegram-first control panel for automated technical audits of public, non-empty repositories in the `LeksikaLang` organization and the `zmlsaggg` personal account.

The project combines GitHub Actions, a Telegram bot, and Aider. The bot controls provider/model selection and audit settings using inline buttons. GitHub Actions performs scheduled or manual audits and opens a separate Pull Request only after an explicit Telegram approval.

**No automatic merge.** Every code change is isolated in a branch and must be reviewed and merged by a human.

## What it does

- Starts one-off coding tasks from Telegram: choose a public repository, type or dictate a prompt, review the transcript, then explicitly confirm dispatch.
- Supports optional local/offline voice transcription with faster-whisper; no speech API key is required.
- Applies a global Telegram Update allowlist before command, callback, and FSM routing; only allowlisted users in private chats are accepted.

- Audits public, non-empty repositories from both `LeksikaLang` and `zmlsaggg`.
- Always skips private repositories, forks, archived repositories, empty repositories, and repositories excluded in Telegram, even when the personal PAT has access to all repositories.
- Sends one recommendation card per repository to Telegram.
- Supports **Run**, **Reject**, and **Add instructions** actions on audit cards.
- Lets the owner choose separate providers and models for audit and coding.
- Lets the owner set API keys from a private Telegram chat; the bot encrypts them with the GitHub Actions repository public key and stores them as GitHub Actions Secrets.
- Lets the owner enable/disable the daily audit, toggle README sharing, and maintain the ignored-repository list.
- Creates a branch and Pull Request after an approved task; never pushes to the target default branch.

The audit model receives repository metadata, up to 160 paths, and a bounded set of source excerpts selected from up to six entrypoint, test, workflow, and configuration files (28,000 characters total by default). HTML files are sampled from their script blocks so single-file browser apps are analyzed as code instead of mostly CSS markup. Common credential literals are redacted before snippets are sent. The README excerpt remains separately controlled by `AUDIT_INCLUDE_README`. The full repository is **not** sent to the audit model; a full checkout happens only for an explicitly approved coding task.

Every recommendation must cite one to three exact source paths and include the observed problem, a small proposed change, a verification step, and confidence. Incomplete, generic, low-confidence, or unsupported responses are withheld from Telegram rather than shown as actionable cards. The coding agent is instructed to re-check the cited evidence and make no changes when it cannot reproduce the issue.

## Telegram controls

The bot is locked to `TELEGRAM_ALLOWED_USER_IDS` at the raw Update middleware, before command/callback/FSM handlers. It accepts only private-chat updates from allowlisted Telegram user IDs. Set this variable before launching the bot; it fails closed if empty. Get your numeric ID from `@userinfobot` (the `/id` command is protected too).

Before starting, set `TELEGRAM_ALLOWED_USER_IDS` in `.env` to your numeric Telegram user ID (get it from `@userinfobot`). The bot deliberately refuses to start with an empty allowlist. Then start the local bot and send `/start` or `/menu`.

| Telegram control | What it does |
|---|---|
| Run audit now | Dispatches an immediate organization audit |
| Audit provider / coder provider | Browses compatible providers from AIMonster |
| Audit key / coder key | Stores the corresponding provider key as a GitHub Actions Secret |
| Status | Shows active providers, models, key presence and settings |
| Ignored repositories | Includes/excludes non-fork, non-archived repositories |
| Auto-audit on/off | Enables/disables the daily scheduled run |
| README on/off | Controls whether a short README excerpt is sent to the audit model |

Commands: `/start`, `/menu`, `/status`, `/id`, `/task`, `/help`.

### Voice input

Use `/task` or the **New task (text / voice)** button, select a repository, then send text or a Telegram voice note. The bot transcribes the note locally and shows a preview; GitHub Actions starts only after you press **Run**. Install the optional recognizer once with `python -m pip install -r requirements-voice.txt`. The first voice note downloads the `base` Whisper model; subsequent transcription runs on the bot PC's CPU. No additional API key is needed. Voice notes are limited to five minutes and 19 MB.

### Provider catalog

The Telegram bot reads the provider catalog from the pinned AIMonster commit:

`zmlsaggg/AIMonster`, catalog commit `60be04bd2028f5c5038bb0a0b0cbbbf8a962bd3a`.

The source snapshot contains 89 providers and 517 models. The Telegram selector filters that catalog to remote HTTPS providers that expose an OpenAI-compatible chat API and do not require local-only runtime configuration. At the pinned revision this produces **73 providers and 417 chat models**.

Local providers such as Ollama/LM Studio, non-chat models, providers requiring extra account-specific URL fields, and non-OpenAI-compatible APIs are excluded from this GitHub-hosted Aider path. Their presence in the source catalog does not mean they are supported by this workflow.

The source catalog is MIT-licensed. Attribution and the upstream license are included in `data/PROVIDERS-NOTICE.md` and `data/PROVIDERS-MIT-LICENSE.txt`.

## GitHub setup

Create a **public** organization repository named `ai-orchestrator` and upload the contents of this project so `.github/`, `scripts/`, `data/`, `bot.py`, and `requirements.txt` are at the repository root.

### Fine-grained Personal Access Token

Create two Fine-grained PATs:

1. `GH_PAT`, resource owner `LeksikaLang`:
   - Include `ai-orchestrator` and the organization repositories the orchestrator may work on.
   - On `ai-orchestrator`: **Contents — Read and write**, **Secrets — Read and write**, **Variables — Read and write**.
   - On target repositories: **Contents — Read and write**, **Pull requests — Read and write**, **Metadata — Read**.

2. `GH_PERSONAL_PAT`, resource owner `zmlsaggg`:
   - Repository access may be set to **All repositories**.
   - The workflow nevertheless requests and audits **public repositories only**. Private repositories are filtered at the API boundary and checked again before any approved coding task.
   - For audits only: **Metadata — Read** and **Contents — Read** are sufficient.
   - To let approved fixes open PRs: **Contents — Read and write** and **Pull requests — Read and write** are required, plus **Metadata — Read**.

GitHub exposes repository Secrets and Variables as separate fine-grained token permissions; selecting only the general Actions permission is not sufficient for the bot's secret/variable API calls. The organization may require an administrator to approve the organization token.

### Actions Secrets

Open `ai-orchestrator → Settings → Secrets and variables → Actions → Secrets`.

Required:
- `GH_PAT` — the `LeksikaLang` Fine-grained PAT.
- `GH_PERSONAL_PAT` — the `zmlsaggg` Fine-grained PAT.
- `TG_BOT_TOKEN` — token from Telegram BotFather.
- `TG_CHAT_ID` — destination private chat or group ID where audit cards should be sent.

Provider keys are added from Telegram and stored as:
- `AUDIT_API_KEY` — provider used for repository audits.
- `CODING_API_KEY` — provider used by Aider.

For backward compatibility, the workflow can also use `LLM_API_KEY` or `GEMINI_API_KEY` when the role-specific secret is absent. Do not put keys in repository files or Variables.

### Actions Variables

Open `ai-orchestrator → Settings → Secrets and variables → Actions → Variables`.

Bootstrap these:
- `ORG_NAME` = `leksikalang`
- `PERSONAL_OWNER` = `zmlsaggg` (optional; this is the default)
- `IGNORED_REPOS` = `ai-orchestrator,.github`

The Telegram bot creates/updates provider settings automatically. It uses:
- `AUDIT_PROVIDER_SLUG`, `AUDIT_PROVIDER_NAME`, `AUDIT_BASE_URL`, `AUDIT_MODEL_ID`, `AUDIT_MODEL_NAME`
- `CODING_PROVIDER_SLUG`, `CODING_PROVIDER_NAME`, `CODING_BASE_URL`, `CODING_MODEL_ID`, `CODING_MODEL_NAME`
- `AUDIT_ENABLED`, `AUDIT_INCLUDE_README`

Optional tuning variables are `AUDIT_DELAY_SECONDS` (default 8), `AUDIT_MAX_REPOS` (default 150), `AUDIT_MAX_SOURCE_FILES` (default 6), `AUDIT_SOURCE_FILE_CHARS` (default 7,500), `AUDIT_SOURCE_TOTAL_CHARS` (default 28,000), and `AUDIT_API_RETRIES` (default 3). The workflow runs compile and unit tests before any audit or approved coding task; provider HTTP 429/5xx and network timeouts use bounded exponential retries.

Defaults use Google AI Studio / Gemini 3.8 Flash for both roles. The key must still be added.

## Run the Telegram bot on Windows

1. Download or clone this repository to your PC.
2. Copy `.env.example` to `.env`.
3. Create a Telegram bot using [@BotFather](https://t.me/BotFather) and put the token in `TG_BOT_TOKEN`.
4. Put the Fine-grained PAT in `GH_PAT`.
5. Set `ORCHESTRATOR_REPO=LeksikaLang/ai-orchestrator` and `ORG_NAME=leksikalang`.
6. Start `start_bot.bat`.
7. Open the bot, send `/id`, copy the **Telegram user ID** into `TELEGRAM_ALLOWED_USER_IDS` in `.env`, and restart the bot.
8. Send `/start`, choose an audit provider and model, choose a coding provider and model, then add each API key using the corresponding button.

The bot must remain running for Telegram button presses to be processed. GitHub's scheduled audit continues independently while the bot is offline, but interactive approval and configuration are unavailable until it reconnects.

Never commit `.env`. The PAT needs `Contents: Read and write` on `ai-orchestrator` for repository dispatch, `Secrets: Read and write` to store provider keys, and `Variables: Read and write` to maintain settings.

## First test

1. In GitHub open `Actions → AI Org Orchestrator`.
2. Run the workflow manually once.
3. Confirm audit cards arrive in Telegram.
4. Approve a small task on a low-risk test repository.
5. Review the generated PR, diff, and CI checks before merging.

The scheduled audit runs daily at 06:00 UTC. It can be enabled/disabled from Telegram. A manual audit started in Telegram still runs even when the daily schedule is disabled.

## Privacy and security notes

- The bot only accepts management actions from IDs in `TELEGRAM_ALLOWED_USER_IDS`.
- API keys are entered only in a private chat. The bot attempts to delete the incoming key message immediately and stores the key as a GitHub-encrypted Actions Secret. Telegram is still an external service; users who do not want to send keys through Telegram should add the secrets manually in GitHub Settings.
- GitHub does not return existing secret values to the bot; the bot can only set, delete, or check whether a secret name exists.
- README sharing is disabled by default. When enabled, the first 1,800 characters are sent to the selected third-party model provider. Selected public source excerpts are also sent for evidence-based review; common credential literals are redacted first.
- Repository file paths, source excerpts, and README text are treated as untrusted input by the audit prompt. The audit is a bounded heuristic review, not a full source-code security scan.
- The coding agent receives the full target repository after explicit approval. Treat its PR as untrusted until reviewed and tested.
- The workflow uses HTTPS provider endpoints only, validates provider/model IDs against the pinned provider catalog, verifies targets against the matching organization/personal token, rejects private/fork/archived/empty repositories, and never merges a PR.
- Never put a secret in a Telegram prompt, issue, commit, or PR description.



### Import keys from a local AI Monster / Free LLM router

Use **Import AI Monster / Free LLM** in the Telegram bot. The bot reads the local config.json and master.key from FREE_LLM_HOME, ~/.aimonster, or the legacy ~/.free-llm, and decrypts the router's AES-256-GCM enc:v1 key values locally.

Only enabled providers marked truly_free or rate_limited_free and supported by the pinned remote HTTPS/OpenAI-compatible catalog are imported. One key per provider is used; keys are not rotated within the same provider to bypass quotas. Provider-domain pins are checked against the trusted catalog.

The bot sends no key values to Telegram or to repository_dispatch. It encrypts the imported map with GitHub's Actions public key and stores it in the FREE_LLM_KEYS_JSON Actions Secret. GitHub Actions receives that secret during an audit and routes Gemini first, then the imported free providers on quota, network, or provider errors. Re-import refreshes the secret; **Clear import** removes only FREE_LLM_KEYS_JSON.
