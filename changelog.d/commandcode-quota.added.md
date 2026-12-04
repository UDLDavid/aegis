- **A Command Code connection shows its account's windows.** An agent pointed
  at Command Code's Anthropic endpoint reported no gauge, because aegis read
  only Claude, OpenCode Go and Cursor. It now reads the agent's `api_key_file`,
  asks `/alpha/billing/credits`, and shows the 5-hour and weekly windows in the
  Fleet: how much of each cap the account has spent and when it resets.
help: usage#the-pool-a-session-draws-on
