# Switchboard — AI Account Switcher

[한국어](README.ko.md)

One place to monitor and switch accounts for AI coding CLIs. The current CLI plugin switches Claude Code, Codex, and Antigravity (`agy`) accounts and displays Grok status in `/account:list`; the native macOS menu-bar prototype reads live usage from Claude, Codex, Grok, and Gemini through Antigravity (`agy`).

## macOS menu-bar app

![Switchboard demo with no personal information](docs/images/switchboard-overview.png)

The app reads Claude/Codex usage APIs, Grok's local `/usage`, and Antigravity's
read-only `/usage` and `/credits` JSON. Normal launches show `LIVE` data only:
when live usage is unavailable, that provider is shown as unavailable rather
than supplemented with sample data. `DEMO` samples are available only through
the explicit `--demo-only` capture mode. The app shows usage/reset times and
provider-reported credits, and recommends an account from the remaining quota.

The provider-focused view is the default. Use `Overview` in the left sidebar to
compare all four providers, or select Claude, Codex, Grok, or Gemini to inspect
account details and available switching actions.

The app uses each provider's unmodified official artwork or icon only to identify
that provider. Switchboard is not affiliated with or endorsed by Anthropic,
OpenAI, xAI/X, or Google; their marks remain their respective owners' property.

| Provider | Status | App action |
|---|---|---|
| Claude | 5-hour/weekly usage, reset, token health | Switch saved account and verify profile, Keychain, and account-ID readback |
| Codex | 5-hour/weekly usage, reset, reset/extra credits | Switch saved account and verify the `auth.json` account ID |
| Grok | Weekly usage and reset | Keep existing sessions intact and launch a new session with the selected `GROK_HOME` profile |
| Antigravity (`agy`) | Gemini model quota and credits | Show CLI re-authentication guidance because no official account-switch command is available |

The Codex CLI refreshes only `~/.codex/auth.json`, so a stored snapshot
(`~/.codex/accounts/auth_{id}.json`) stays pinned to its registration-time token
and eventually reads as expired. The account list and switch screens write the
active `auth.json` back to its owning snapshot on entry, keeping the active
account out of that drift. A newer snapshot is never downgraded, and symlinked
snapshots are refused. A snapshot that already expired while inactive cannot be
revived this way and still needs `codex login` for that account.

Grok's web-only usage-reset count and expiry have no stable local API, so the
app does not guess them. It links to the web Usage page and never applies a reset,
purchases credits, or enables auto top-up.

### App installation

Extract `Switchboard-macos.zip` from a GitHub Release and place
`Switchboard.app` in `~/Applications`, or build and install it locally:

```bash
git clone https://github.com/lee-ji-hoon/ai-account-switcher.git
cd ai-account-switcher
prototype/switchboard-menubar/install.sh
open "$HOME/Applications/Switchboard.app"
```

LIVE reads and switching require Python 3.8 or later (Homebrew Python or the
`python3` supplied with Xcode Command Line Tools). Local builds also require
Xcode Command Line Tools and macOS 14 or later. The release app is ad-hoc signed; if macOS blocks it, Control-click the app in Finder and
choose **Open**, or use the local-build path above.

Before publication, both the local release gate and GitHub Actions run the full
Python suite on the supported minimum, Python 3.8. GitHub then builds on the
`macos-15` runner and verifies the app bundle and signature before
publishing the release ZIP.

For multiple Grok accounts, authenticate each official `GROK_HOME` profile once;
do not copy credential files:

```bash
mkdir -p "$HOME/.grok-profiles/personal"
GROK_HOME="$HOME/.grok-profiles/personal" grok login --oauth

mkdir -p "$HOME/.grok-profiles/work"
GROK_HOME="$HOME/.grok-profiles/work" grok login --oauth
```

Switchboard lists only authenticated `~/.grok` and `~/.grok-profiles/*` homes
and never copies or swaps their `auth.json` files.

## Claude plugin installation

```bash
# Register marketplace (once)
claude plugin marketplace add https://github.com/lee-ji-hoon/ai-account-switcher.git

# Install plugin
claude plugin install account@lee-ji-hoon

# Restart Claude Code
```

After installation, your current account is automatically registered on session start, and terminal aliases (`account`, `account-list`, `account-switch`) are set up.

## Features

- **Account Switching** — Switch to saved accounts instantly without logging out
- **setup-token Accounts** — Register the one-year token from `claude setup-token` and switch between it and your `/login` accounts
- **Automatic Switching** — Optionally move to another account when the current one reaches its 5h or weekly limit (off by default)
- **Auto Token Refresh** — Refreshes all tokens on session start; refreshes expiring tokens on each message; a rotated token is saved even if the session or hook is interrupted
- **Usage Monitoring** — Current session (5h) / weekly (7d) usage with progress bars, plus model-scoped weekly limits such as Fable (AGY usage is fetched in parallel with Claude accounts)
- **Auto Plan Detection** — Free / Pro / Team / Max5 / Max20
- **Organization Support** — Manages personal and org accounts separately, even with the same email; a renamed team is picked up automatically by `list` and `switch`

## Commands

| Command | Description |
|---------|-------------|
| `/account:list` | List accounts + real-time usage |
| `/account:add [name]` | Save current account (register a setup-token with `account add` in a terminal) |
| `/account:switch [number\|name]` | Switch account (the ID works too) |
| `/account:remove [id]` | Delete account |
| `/account:check` | Check token status |
| `/account:set-plan [id] [plan]` | Set Plan manually |
| `/account:export` | Export account as JSON |
| `/account:import [json]` | Import accounts from another machine |
| `/account:logs` | View token refresh logs |
| `/account:repair` | Diagnose & fix installation issues |
| `/account:report` | Auto-create GitHub Issue with diagnostics |

## Example

```
/account:list

  Claude Accounts
  ───────────────────────────────────────────────────────
  [1] ● work @Team [Max5] - active
      work@company.com
      now   ██░░░░░░░░░░ 24% | ⏱ 4h 27m
      week  ██████░░░░░░ 51% | ⏱ 87h 27m
      Fable ███░░░░░░░░░ 28% | ⏱ 87h 27m
      token 🔑 6h 15m remaining

  [2]   personal [Pro]
      me@gmail.com
      week ███░░░░░░░░░ 30% | ⏱ 120h 10m
      token 🔑 3h 42m remaining
  ───────────────────────────────────────────────────────
```

## How It Works

```mermaid
flowchart LR
    subgraph Hooks
        A[Session Start] --> B[Auto-register + Refresh all tokens]
        C[Message Submit] --> D{Expires within 1h?}
        D -->|Yes| E[Refresh token]
        D -->|No| F[Skip]
    end

    subgraph Account Management
        G["account:add"] --> H[Save to Keychain]
        I["account:switch"] --> J[Swap token]
    end
```

The message check runs in `bin/switchboard`, a prebuilt universal binary (Apple silicon and Intel), so Python does not start when there is nothing to refresh. Python still refreshes the tokens, and runs the whole check if the binary is missing or does not finish.

### Data Storage

| Item | Location |
|------|----------|
| Account index | `~/.claude/accounts/index.json` |
| OAuth tokens | macOS Keychain + `~/.claude/accounts/credential_*.json` |
| setup-token | macOS Keychain `Switchboard-claude-setup-token` |
| Profiles | `~/.claude/accounts/profile_*.json` |
| Refresh logs | `~/.claude/accounts/logs/token-refresh.log` |

## Terminal Usage

After installation, you can use it directly from the terminal:

```bash
account              # Help
account list         # List accounts
account switch       # Interactive switch
account switch 2     # By the number shown in the list, or by name
account auto         # Automatic switching: settings and status
account-list         # Shortcut alias
account-switch       # Shortcut alias
```

### setup-token accounts

Register a token created by `claude setup-token` from a terminal. The token is typed into a hidden prompt; it is never accepted in chat or as a command argument.

```bash
account add          # Claude → register with setup-token
account switch 3     # The registered account, by its list number or name
claude               # In a new terminal, runs with that token
```

- Open a new terminal after the first registration so that `claude` picks it up, or run `account launch`.
- Your `/login` credential is left untouched. Choose a `/login` account in `account switch` to go back.
- Usage is read by sending `claude` one short question, which consumes a little of that account's quota. Terminal screens ask again after 10 minutes; the menu-bar app, the dashboard, and a `list` that does not run in a terminal (`/account:list`, scheduled jobs) after 30.
- It does not apply to `command claude`, absolute paths, IDEs, or sessions using `CLAUDE_CONFIG_DIR`.
- Remote Control does not work with this token. The token is not refreshed automatically; register a new one when it expires.
- Tokens are excluded from `export` and `push`.

### Automatic switching

Off by default. When it is on, sending a message checks the current account at most every 5 minutes, in the background, and changes the Claude login on this Mac once a limit is reached.

```bash
account auto                             # Settings, usage, and what it would do now
account auto on                          # Or: account auto off
account auto set 5h=90 week=95           # Limits for every account (percent)
account auto set work priority=1 5h=80   # One account; a lower priority number goes first
account auto set personal use=off        # Never move to or away from this account
```

- An account is a candidate only if its token works, both usage windows are known, and both are at least 10 points below its limits. It never moves to an account whose usage is unknown.
- Candidates are ordered by priority, then by 5h usage in steps of 10 points, then by the weekly quota that would be lost soonest. It does not move back when a higher-priority account recovers.
- setup-token accounts are excluded until you turn them on with `use=on`: switching to one only affects newly started `claude` processes, and only usage checked within the last 30 minutes counts. They are also skipped while new terminals do not load Switchboard's `claude` shell function.
- A failed switch is undone and pauses automatic switching for 30 minutes. The last 20 moves are shown by `account auto`, and the next message tells you about a move.
- Sessions using `CLAUDE_CONFIG_DIR` neither trigger it nor follow it.
- It also leaves an account you switched to by hand once that account reaches a limit. Set `use=off` on an account to stay on it.
- A switch may stop Remote Control on this Mac.
- Claude Code 2.1.339 and later can ask which account to use before an existing conversation continues on another account, including in VS Code and background sessions. Choose "don't ask again" there, or set `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1`, if sessions must continue unattended.

## Multi-Mac Sync (Optional)

Sync account data across multiple Macs via Telegram Bot.

```bash
# On Mac A
/account:push          # Send to Telegram

# On Mac B
/account:pull          # Receive from Telegram
```

Setup: Add `bot_token` and `chat_id` to `~/.claude/hooks/telegram-config.json`.

## Troubleshooting

### `/account:repair` — Auto Diagnostics

Automatically diagnoses and fixes installation issues, token errors, and duplicate accounts.

### `/account:report` — Bug Report

If the issue persists, run `/account:report` to collect diagnostics and auto-create a GitHub Issue.

### Manual Checks

```bash
# Token status
/account:check

# Refresh logs
/account:logs

# Log file directly
cat ~/.claude/accounts/logs/token-refresh.log
```

## Requirements

- macOS (uses Keychain)
- Python 3.8+
- Claude Code CLI

## Contributing

Report bugs or suggest features via [Issues](https://github.com/lee-ji-hoon/ai-account-switcher/issues).
Run `/account:report` in a Claude Code session to auto-create an Issue with diagnostic info.

## License

MIT
