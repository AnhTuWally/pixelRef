"""New session, Rebuild and Resume: what the Agent panel's buttons do around the running ``claude``.

* **New session** ends the running conversation and starts a fresh one. Just before it starts, the
  bridge is given a *seed* (``session.seed``): when the new conversation begins, the "You added"
  items of the old one are copied into its section, and the SessionStart hook tells the agent about
  them (and about a recap, when there is one).
* **Rebuild** first asks the running agent, by typing a prompt into the terminal, to write a recap
  with the ``session_recap`` tool. When the recap arrives (the bridge's ``agent.recap`` event) a new
  session starts with it; when nothing arrives within :data:`REBUILD_TIMEOUT_MS`, it starts without
  one and says so. Stop cancels a rebuild.
* **Resume** continues an older conversation (``claude --resume <id>``) after asking whether to end
  the running one.

:class:`SessionFlow` needs only the controller, a way to reach the bridge (``bridge() -> Bridge``),
and a ``confirm(text) -> bool`` question, so it is tested without the app.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

log = logging.getLogger(__name__)

REBUILD_TIMEOUT_MS = 180_000
SUBMIT_DELAY_MS = 300  # between typing the prompt and pressing Enter (a burst with Enter reads as a paste)
RECAP_GRACE_MS = 2_000  # after the recap arrives: the agent's tool call finishes before the session ends
REBUILD_PROMPT = (
    "pixelRef is starting a fresh session for this work. Please call the session_recap tool now with a recap "
    "for the next session, in at most 300 words of Markdown: the decisions made, the current state, the open "
    "tasks and the key files. Then stop; don't continue with other work."
)
TIMEOUT_NOTICE = "The agent didn't write a recap in time: started a new session without one."
USAGE_HINT, USAGE_STRONG = 50.0, 80.0


def usage_level(percent: float | None) -> int:
    """0 below half full, 1 from :data:`USAGE_HINT` %, 2 from :data:`USAGE_STRONG` %."""
    if percent is None:
        return 0
    return 2 if percent >= USAGE_STRONG else 1 if percent >= USAGE_HINT else 0


class SessionFlow(QObject):
    changed = Signal()     # a rebuild started or ended
    notice = Signal(str)   # something the user should read (a rebuild that timed out)

    def __init__(self, controller: Any, bridge: Callable[[], Any] | None = None,
                 confirm: Callable[[str], bool] | None = None, run: Callable[..., Any] | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.bridge = bridge or (lambda: None)
        self.confirm = confirm
        self.run = run
        self.rebuilding: dict[str, Any] | None = None
        self.timeout_ms = REBUILD_TIMEOUT_MS
        self.submit_delay_ms = SUBMIT_DELAY_MS
        self.recap_grace_ms = RECAP_GRACE_MS
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._timed_out)
        controller.session_ended.connect(self._ended)

    # ---- New session ---------------------------------------------------------------------------

    def new_session(self, recap: str | None = None) -> bool:
        """End the running conversation (if any) and start a fresh one that carries over the "You
        added" items of the last one, and ``recap``."""
        controller = self.controller
        new_id = str(uuid.uuid4())
        previous = controller.session_id
        bridge = self.bridge()
        if bridge is not None and (previous or recap):
            try:
                bridge.handle("session.seed", {"session_id": new_id, "from_session": previous or "",
                                               "recap": recap or ""})
            except Exception:  # noqa: BLE001  (the new session still starts, just without the carry-over)
                log.exception("seeding the new agent session failed")
        return controller.restart(session_id=new_id)

    # ---- Rebuild -------------------------------------------------------------------------------

    def rebuild(self) -> bool:
        """Ask the agent for a recap, then start a new session with it (see the module docstring).
        When the active backend doesn't support MCP recaps, starts a fresh session directly."""
        if self.rebuilding is not None:
            return False
        controller = self.controller
        if not controller.running:
            return self.new_session()
        backend = getattr(controller, "backend", None)
        if backend is not None and not backend.supports_recap:
            return self.new_session()
        self.rebuilding = {"session_id": controller.session_id}
        controller.write(REBUILD_PROMPT.encode())
        QTimer.singleShot(self.submit_delay_ms, self._submit)
        self.timer.start(self.timeout_ms)
        self.changed.emit()
        return True

    def _submit(self) -> None:
        if self.rebuilding is not None:
            self.controller.write(b"\r")

    def on_recap(self, payload: Any) -> bool:
        """The bridge's ``agent.recap`` event: when a rebuild waits for it, start the new session."""
        payload = getattr(payload, "payload", payload)
        if self.rebuilding is None or not isinstance(payload, dict):
            return False
        if payload.get("session_id") != self.rebuilding.get("session_id") or "recap" in self.rebuilding:
            return False
        self.timer.stop()
        self.rebuilding["recap"] = str(payload.get("text") or "")
        QTimer.singleShot(self.recap_grace_ms, self._start_after_recap)
        return True

    def _start_after_recap(self) -> None:
        if self.rebuilding is None or "recap" not in self.rebuilding:
            return  # cancelled meanwhile
        recap = self.rebuilding["recap"]
        self._finish()
        self.new_session(recap or None)

    def cancel_rebuild(self) -> bool:
        if self.rebuilding is None:
            return False
        self._finish()
        return True

    def _finish(self) -> None:
        self.timer.stop()
        self.rebuilding = None
        self.changed.emit()

    def _timed_out(self) -> None:
        if self.rebuilding is None:
            return
        self._finish()
        self.notice.emit(TIMEOUT_NOTICE)
        self.new_session()

    def _ended(self, info: dict[str, Any]) -> None:
        """The session ended while waiting for its recap (the user typed /exit): no rebuild. Once
        the recap is in, the new session still starts."""
        if self.rebuilding is not None and info.get("session_id") == self.rebuilding.get("session_id") \
                and "recap" not in self.rebuilding:
            self._finish()

    # ---- Stop, resume, stale items ---------------------------------------------------------------

    def stop(self) -> None:
        """Stop cancels a rebuild too."""
        self.cancel_rebuild()
        self.controller.stop()

    def resume(self, session_id: str, project_dir: str | None = None, backend_id: str | None = None) -> bool:
        """Continue the conversation ``session_id`` (asking first when another one is running)."""
        controller = self.controller
        if not session_id:
            return False
        if controller.running:
            if controller.session_id == session_id:
                return False
            question = "End the running agent session and resume the conversation of this section?"
            if self.confirm is not None and not self.confirm(question):
                return False
        self.cancel_rebuild()
        if backend_id and hasattr(controller, "set_backend"):
            controller.set_backend(backend_id)
        return controller.restart(resume=session_id, project_dir=project_dir)

    def aside_stale(self) -> list[str]:
        """Set aside the conversation's stale context items (one undo step)."""
        if self.run is None:
            return []
        return list(self.run("agent_bridge.context_aside_stale", self.controller.session_id or "") or [])
