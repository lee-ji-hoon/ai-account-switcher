---
description: Save the currently logged-in account. Triggered by "add account", "save account", "register account".
disable-model-invocation: true
argument-hint: [name]
allowed-tools: [Bash, AskUserQuestion]
---

# Account Add

Saves the currently logged-in Claude account.

## Instructions

1. Run the add command and **display the result to the user as-is**:
```bash
python3 "${CLAUDE_PLUGIN_ROOT}/account_manager.py" add $ARGUMENTS
```

2. If the message "Account already registered" is displayed:
   - Use AskUserQuestion to present the following options:
     - "Refresh token only" - Update with the current Keychain token
     - "Re-login and refresh" - Guide to /login
     - "Cancel"

3. Execute based on the selection and **display the result to the user as-is**:
   - If "Refresh token only" is selected:
     ```bash
     echo "1" | python3 "${CLAUDE_PLUGIN_ROOT}/account_manager.py" add
     ```
   - If "Re-login" is selected: Guide to run /login and retry

**Important**: After every command execution, show the output to the user as-is without code blocks.

## Notes

- Plan is auto-detected from the credential (rateLimitTier, subscriptionType)
- If the name is omitted, it is auto-generated from displayName or email
- A token from `claude setup-token` cannot be registered from this conversation. Ask the user to run `account add` in their own terminal and choose setup-token, where the token is typed into a hidden prompt. Never ask for the token in chat or pass it as an argument
- Even with the same email, different Team/Organization accounts are registered separately
