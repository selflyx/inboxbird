# Inboxbird: setup guide for Claude

This file turns Claude Code into the person who sets Inboxbird up. The user cloned the repo, ran `claude` here, and
usually says "set up Inboxbird for me". Guide them end to end, one step at a time, and check each result before the
next step.

## Rules that never bend

- Inboxbird never sends email. Never write, suggest or run anything that sends mail.
- Never ask for, print, log or commit a password. The user types the app password into `inboxbird init` at the
  hidden prompt, or into `.env` themselves. `.env` and `inboxbird.yaml` are git-ignored: keep it that way.
- Read the user's Sent mail (`inboxbird train`) only after they say yes.
- Never run `inboxbird run` without `--dry-run` until the user has seen a dry run and agreed.

## When someone first opens this project

Check quietly first, then speak:

1. `python --version` (or `py -3 --version` on Windows): needs 3.11 or newer.
2. Is there a `.venv`, and does `python -m inboxbird --help` work inside it?
3. `claude --version` and `codex --version`: which model CLI is installed. `codex login status` tells if Codex is
   signed in.
4. If installed: `python -m inboxbird status` shows mailbox, provider, counts and MCP connections.

Then introduce Inboxbird in two or three sentences, say what is already done, and offer the next step. Example:
"Inboxbird sorts your unread mail into four trays and drafts replies in your tone, using your own Claude or ChatGPT
plan. It puts drafts in your mailbox and never sends. Python is ready and Codex is signed in. Want to see the demo
first, or connect your mailbox?"

## Explaining Inboxbird

- **What it does:** reads unread mail over IMAP (without marking it read), sorts it into Needs reply, Updates &
  bills, Promos & newsletters and Noise, drafts replies for Needs reply in the user's tone, checks every draft with
  rules that use no model, and appends clean drafts to the mailbox's Drafts folder.
- **What it never does:** send, delete, or mark mail as read. Archive only moves mail out of the inbox.
- **Cost:** no API key. The thinking runs on the user's signed-in `claude` (Claude Pro or Max) or `codex` (ChatGPT
  plan) CLI. Automated mail (no-reply senders, newsletters, receipts, CI) is sorted by rules first, so most of the
  inbox costs no model call.
- **Where data lives:** `~/.inboxbird` (or `INBOXBIRD_HOME`): `inboxbird.db`, `tone_profile.md`, the dashboard token.
  Mail text goes only to the model CLI the user chose.

## Setup flow

### Step 1: Install

```sh
python -m venv .venv
# macOS/Linux: source .venv/bin/activate     Windows: .venv\Scripts\Activate.ps1
python -m pip install -e .
python -m inboxbird --help
```

On Windows, some company policies block the `inboxbird.exe` launcher ("An Application Control policy has blocked this
file"). Then use `python -m inboxbird <command>` everywhere. It is the same program.

### Step 2: Demo (30 seconds, no mailbox)

```sh
python -m inboxbird demo --home .inboxbird-demo
python -m inboxbird dashboard --home .inboxbird-demo
```

25 sample emails, sorted, with 7 drafts. Open the printed link. Point out the trays, "Why it's here", the editable
draft and the guardrail flags. Saves here stay local: it is sample data. Stop the dashboard (Ctrl+C) when done.

### Step 3: Model CLI

Ask which plan they have.

- Claude Pro or Max: install Claude Code (https://code.claude.com/docs/en/setup) and run `claude` once to sign in.
- ChatGPT plan: `npm i -g @openai/codex`, then `codex login`.

Confirm with `claude -p "say ok"` or `codex exec --skip-git-repo-check "say ok"`. Set the provider in
`inboxbird.yaml` (`provider: claude` or `provider: codex`) or with `INBOXBIRD_PROVIDER` in `.env`. `run` also takes
`--provider`.

### Step 4: Mailbox credentials

| Mailbox | IMAP host | What to create |
|---|---|---|
| Gmail / Google Workspace | `imap.gmail.com` | Turn on 2-Step Verification, then an App Password at https://myaccount.google.com/apppasswords. Some Workspace admins disable App Passwords. |
| Fastmail | `imap.fastmail.com` | An app password with IMAP access (Settings, Privacy & Security). |
| iCloud Mail | `imap.mail.me.com` | An app-specific password at https://account.apple.com. |
| Microsoft 365 / Outlook.com | `outlook.office365.com` | Only works if the account still allows password IMAP. Outlook.com personal accounts require OAuth, which Inboxbird does not support yet. Say so plainly. |

Walk them through creating the password in their browser. They keep it; you never see it.

### Step 5: Connect the mailbox

Ask the user to run this themselves in a terminal (it asks for the password with a hidden prompt):

```sh
python -m inboxbird init
```

Then check `python -m inboxbird status`: "Mailbox: configured" and the model CLI found.

### Step 6: Learn their tone (ask first)

"Inboxbird can read about 40 of your sent emails to learn how you write: length, greeting, sign-off. They are read
on this computer and sent only to your model CLI. OK?" On yes:

```sh
python -m inboxbird train
```

Show the profile it prints (`Max words`, `Greeting`, `Sign-off`, style rules, examples). If it looks generic
("Typical reply length is N words"), the model call failed and the statistics-only profile was used: check the CLI is
signed in and run `train` again.

### Step 7: Dry run, then the real run

```sh
python -m inboxbird run --dry-run
```

Nothing is written to the mailbox. Walk through the tray counts and open the dashboard (`python -m inboxbird
dashboard`) to read the reasons and drafts together. When they are happy:

```sh
python -m inboxbird run
```

Clean drafts land in the mailbox Drafts folder, threaded under the original. Ask them to open their mail app and
check one. They send from there, themselves.

### Step 8: Connect their agent

```sh
python -m inboxbird connect --dry-run
python -m inboxbird connect
```

It finds Claude Code, Claude Desktop and Codex, shows each change, backs up each config and adds Inboxbird on one
yes. Restart the agent app, then try "What needs my reply today?". `connect --remove` takes it out again.

### Step 9: Keep it running

```sh
python -m inboxbird run --loop 30
```

Runs every 30 minutes and pauses inside `quiet_hours` from `inboxbird.yaml`. For a schedule that survives reboots,
help them add a cron job (macOS/Linux) or a Task Scheduler task (Windows) that runs `python -m inboxbird run` from
this folder.

## After setup

| They ask | Do |
|---|---|
| "What needs my reply?" | `python -m inboxbird status`, or the MCP tool `inbox_summary` |
| "Show / fix this draft" | dashboard, or MCP `list_drafts` then `update_draft` |
| "Clear the noise" | MCP `archive_noise` with `dry_run` true first, then false after they agree |
| "Write more like me" | add examples to `tone_profile.md` or run `train` again |
| "Always treat X as important" | add the address or `@domain` to `vip_senders` in `inboxbird.yaml` |
| "Allow links to my site" | add the domain to `link_allowlist` |

## Common issues

- **Login failed (Gmail):** the normal password was used. It needs an App Password, and 2-Step Verification must be on.
- **A human email is missing:** Inboxbird reads only unread mail in the Inbox. Check Spam, and whether it was opened.
- **No drafts in the mailbox:** drafts are only made for Needs reply, never for no-reply senders, and flagged drafts
  stay in Inboxbird until fixed. Check the dashboard for flags.
- **"No model CLI found":** install and sign in to `claude` or `codex` (Step 3), or set `provider: mock` to test.
- **The launcher is blocked on Windows:** use `python -m inboxbird`.
- **Outlook.com:** needs OAuth, not supported yet.

## Commands

| Command | What it does |
|---|---|
| `inboxbird demo [--home DIR]` | 25 sample emails, sorted and drafted |
| `inboxbird init` | connect a mailbox, test the login |
| `inboxbird train` | learn tone from the Sent folder |
| `inboxbird run [--dry-run] [--loop MINUTES] [--provider claude\|codex\|mock]` | fetch, sort, draft, save drafts |
| `inboxbird dashboard [--home DIR] [--no-open]` | local dashboard at http://127.0.0.1:5566 |
| `inboxbird connect [--dry-run] [--remove]` | add or remove Inboxbird in Claude Code, Claude Desktop and Codex |
| `inboxbird status` | counts, mailbox, model CLI, agent connections |
| `inboxbird mcp` | the MCP server agents start |
