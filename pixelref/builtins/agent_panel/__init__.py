"""The Agent panel: a terminal coding agent docked beside the board.

The panel is a real terminal (a pseudo-terminal on Linux, shown with xterm.js) running the
user's chosen terminal agent (Claude Code, Antigravity, Codex, Gemini CLI, or a custom command;
see :mod:`.backends`) in a project folder. Above the terminal, a slim context strip: the agent
selector, the project folder, the session's name, how full the conversation is, Start/Stop.

Other plugins drive it through the ``agent_panel`` service (``ui.AgentPanelController``):
``start(resume=None, fork=False, initial_prompt=None)``, ``stop()``, ``restart(...)``,
``set_backend(backend_id)``, ``set_usage(percent, tokens, window)`` (fed from the bridge's
``agent.status`` events), ``set_counts({"added", "read", "aside"})`` and the ``session_started`` /
``session_ended`` / ``usage_changed`` / ``counts_changed`` signals. Custom backends can be added
with ``backends.register_backend``.
"""

from __future__ import annotations

from typing import Any


def activate(ctx: Any) -> None:
    """Nothing without the UI: the panel is all there is."""


def activate_ui(ui: Any) -> None:
    from .ui import activate_agent_panel_ui

    activate_agent_panel_ui(ui)
