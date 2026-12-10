"""Claude's artifacts (claude.ai pages) in the Mini App.

- :mod:`.helper` talks to a headless Claude Code that never takes a turn
  and calls the claude.ai artifacts connector for aipager (``mcp_call``),
  so aipager never reads a credential or calls claude.ai itself.
- :mod:`.service` keeps the list, the pages (in memory only), the one-use
  view tickets and the owner's share list, and decides who sees what.
- :mod:`.page` builds the isolated page the Mini App shows.

Daemon side only: never in the hook's import closure.
"""
