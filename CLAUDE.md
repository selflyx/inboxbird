# Set up Inboxbird

When the user says “set up Inboxbird for me,” work through these steps in order. Verify each result before moving on. Keep credentials out of chat, shell arguments, logs, and version control. The user enters their app password directly in the terminal at the hidden prompt.

1. Run `python --version` and check for Python 3.11 or newer. On Windows you can use `py -3` if `python` is unavailable.
2. Create a virtual environment with `python -m venv .venv` if one is missing. Activate it with `source .venv/bin/activate` on macOS/Linux or `.venv\Scripts\Activate.ps1` in PowerShell. Run `python -m pip install -e .` from this checkout and confirm `inboxbird --help` works.
3. Choose a separate directory for sample data. On macOS/Linux, run `demo_home="$(mktemp -d)"`, then `inboxbird demo --home "$demo_home"` and `inboxbird dashboard --home "$demo_home"`. On Windows, use a fresh folder under the user's temp directory and give both commands that same path. Check the demo summary and open the dashboard to review a sample draft. Stop the demo dashboard before starting another one.
4. Check that the user's preferred model CLI, Claude Code or Codex, is installed and that they can sign in. For the real mailbox, help them get the IMAP server and credentials:

   | Mailbox | Host and credential |
   | --- | --- |
   | Gmail | `imap.gmail.com`. Enable 2-Step Verification and create a [Google App Password](https://myaccount.google.com/apppasswords) if the account permits it. |
   | Outlook / Microsoft 365 | `outlook.office365.com`. Check the account's IMAP authentication policy. Inboxbird's password login requires a mailbox that supports it. OAuth-only accounts require a different client. |
   | Fastmail | `imap.fastmail.com`. Create a Fastmail app password with mail access. |
   | iCloud Mail | `imap.mail.me.com`. Generate an app-specific password in the Apple Account settings. |

5. Have the user run `inboxbird init` in their terminal. Verify that the login succeeds and that `inboxbird status` reports a configured mailbox and model CLI. The setup places credentials in the private Inboxbird home's `.env`.
6. Run `inboxbird train` with the user's approval to read Sent mail. Confirm a tone profile was written. Run `inboxbird run --dry-run` and check the tray counts and flagged drafts. It fetches unread mail and keeps draft changes local.
7. Run `inboxbird connect --dry-run` and review the planned agent configuration with the user. Then run `inboxbird connect`, approve the changes, restart the agent client, and try “What needs my reply today?”
