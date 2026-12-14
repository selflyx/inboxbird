# Inboxbird

<!-- mcp-name: io.github.selflyx/inboxbird -->

The open-source inbox assistant that lives inside your agent, on your Claude or ChatGPT plan. Sorts your inbox, drafts replies in your tone, never sends.

![Inboxbird sorts unread mail into four trays, drafts a reply in your tone and saves it to Drafts without sending](https://raw.githubusercontent.com/selflyx/inboxbird/main/docs/demo.gif)

[![CI](https://github.com/selflyx/inboxbird/actions/workflows/ci.yml/badge.svg)](https://github.com/selflyx/inboxbird/actions/workflows/ci.yml) [![License MIT](https://img.shields.io/badge/license-MIT-245e45)](https://github.com/selflyx/inboxbird/blob/main/LICENSE) ![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-245e45)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/dashboard-1440-dark.png">
  <img src="https://raw.githubusercontent.com/selflyx/inboxbird/main/docs/screenshots/dashboard-1440-light.png" alt="Inboxbird dashboard with a draft reply open">
</picture>

## Inside your agent

Ask Claude Code, Claude Desktop, or Codex **“What needs my reply today?”** Inboxbird’s local MCP server can show urgent messages, search the inbox, and let you review or edit a draft. Open the dashboard for a side-by-side view of the original message, why it landed in its tray, and the reply you can edit or save.

## No model API bill

| Mode | What powers it | What you need |
| --- | --- | --- |
| Claude | Your signed-in Claude Code CLI | A Claude account with Claude Code access |
| Codex | Your signed-in Codex CLI | A ChatGPT account with Codex access |
| Demo | Built-in sample data and a deterministic model substitute | Python only |

Inboxbird requires no model API key. Subscription-mode use counts against the CLI account’s usage allowance. Sign in with your plan when installing [Claude Code](https://code.claude.com/docs/en/authentication) or [Codex](https://developers.openai.com/codex/cli).

## What it does

| Tray | What you’ll find |
| --- | --- |
| Needs reply | Questions, requests, and threads that need your attention. Inboxbird drafts replies for this tray. |
| Updates & bills | Receipts, alerts, calendar updates, and other transactional mail. |
| Promos & newsletters | Subscriptions and bulk mail. |
| Noise | Low-value mail you can archive from a review screen. |

```text
IMAP Inbox --> Sort into four trays --> Needs reply --> Draft in your tone
IMAP Sent  --> Learn your tone ------------------------------^
                                                              |
Mailbox Drafts <-- Clean draft <-- Run checks <---------------+
                                      |
                                      +--> Flag for review
```

## Quick start

```sh
pip install inboxbird
```

Or clone the repository, so Claude can set it up for you:

```sh
git clone https://github.com/selflyx/inboxbird.git
cd inboxbird
```

### Let Claude set it up

Run `claude` in the cloned folder and say “Set up Inboxbird for me.” The setup steps are in [CLAUDE.md](https://github.com/selflyx/inboxbird/blob/main/CLAUDE.md).

### Set it up yourself

From the repository root, create and activate a Python 3.11+ virtual environment.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

In Windows PowerShell, replace the activation command with `.\.venv\Scripts\Activate.ps1`.

**Try the demo first.** The mailbox, replies, and senders are sample data. Keep the demo in its own Inboxbird home before trying real mail.

```sh
INBOXBIRD_HOME="$PWD/.inboxbird-demo" inboxbird demo
INBOXBIRD_HOME="$PWD/.inboxbird-demo" inboxbird dashboard
```

In PowerShell, set `$env:INBOXBIRD_HOME = "$PWD/.inboxbird-demo"`, then run those two commands without the shell prefixes. Run `Remove-Item Env:INBOXBIRD_HOME` when you’re ready to switch back to your regular home.

**Connect a mailbox.** Install and sign in to your preferred CLI first. Initialize the mailbox, learn your tone, and preview a run.

```sh
inboxbird init
inboxbird train
inboxbird run --dry-run
inboxbird dashboard
```

When you’re ready to let Inboxbird save clean replies to the mailbox’s Drafts folder, run `inboxbird run`. Review drafts in your mail app before you send them yourself.

### Connect your agent

```sh
inboxbird connect --dry-run
inboxbird connect
```

Preview the configuration changes, apply them, and restart the agent if it was open. Try asking “Show me the replies that need my attention today.”

## Safety and privacy

- **Inboxbird never sends email.** It reads mail over IMAP without marking messages as read. Saving creates a mailbox draft. Archiving moves a message out of the inbox.
- **Every saved draft passes checks.** Inboxbird flags empty replies, unfilled placeholders, unexpected links, replies beyond the tone limit, unsupported attachment claims, and drafts that quote the original back in full.
- **The dashboard binds to loopback.** Open the token URL printed by the terminal. Treat it as a password for the dashboard session.
- **Your local home** is `~/.inboxbird` by default. It holds `inboxbird.db` with mail, triage, drafts, and activity, `tone_profile.md`, and the current dashboard token. The mailbox password belongs in your environment or local `.env` file. Keep these files private.
- **The model runs through your chosen CLI.** Selected mail text can be included in prompts that the CLI processes through its provider. The dashboard and SQLite store run locally. Check your provider’s data policy before connecting sensitive mail.

## FAQ

**How do I connect Gmail?** Enable 2-Step Verification and create an app password if your account permits it. Use that password with `imap.gmail.com` on port 993. [Google app password instructions](https://support.google.com/accounts/answer/185833)

**Does Outlook.com work?** Microsoft requires OAuth2 for Outlook.com IMAP. The current Inboxbird mailbox setup uses password-based IMAP, so those accounts require an OAuth2 integration first. [Microsoft personal account IMAP settings](https://support.microsoft.com/en-us/outlook/settings-for-imap4-access-to-microsoft-personal-email-accounts)

**Which plans work?** Use an account that can sign in to the Claude Code or Codex CLI. Workspace administrators may control access. The demo needs neither an account nor a configured mailbox. [Claude Code account access](https://code.claude.com/docs/en/authentication) · [Codex plan access](https://developers.openai.com/codex/pricing)

**Where do I review drafts?** Use the dashboard for the original message, triage reason, reply editor, and guardrail results. Saved drafts appear in the mailbox’s Drafts folder. Demo saves stay in its local database. [Dashboard guide](https://github.com/selflyx/inboxbird/blob/main/docs/dashboard.md)

## Contributing

Install development dependencies, then run lint and tests. Use invented addresses on `.example` domains when contributing fixtures.

```sh
python -m pip install -e ".[dev]"
ruff check src tests
pytest -q
```

## License and credits

Inboxbird is available under the [MIT License](https://github.com/selflyx/inboxbird/blob/main/LICENSE). Third-party acknowledgments are in [NOTICE](https://github.com/selflyx/inboxbird/blob/main/NOTICE).

Built and maintained by [Selflyx](https://selflyx.com). We build, deploy and maintain AI systems in production.
