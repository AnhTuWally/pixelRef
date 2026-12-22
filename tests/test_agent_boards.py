"""The user's own board and the agent board: starting leaves the open board alone, the tools work on
it, and the agent's private board stays out of the Files list, Recent Files and the workspace."""

from __future__ import annotations

import json
import os
from pathlib import Path

from harness import TMP, make, raises
from PySide6.QtCore import QSettings

# Never the real socket: a pixelRef the developer has open may be listening on it.
os.environ["PIXELREF_AGENT_SOCKET"] = str(TMP / "agent-boards-test.sock")

from pixelref.builtins.agent_bridge.board import BoardError, session_board_path  # noqa: E402


class App:
    """The app with the bridge on and the user's own board open."""

    def __init__(self, name: str, saved: bool = True) -> None:
        self.folder = TMP / name
        self.folder.mkdir(exist_ok=True)
        self.h = make()
        self.h.session.plugins.set_enabled("agent_bridge", True)
        self.bridge = self.h.service("agent_bridge")
        self.note = self.h.run("create_note", "my idea", [0.0, 0.0])
        self.path = self.folder / "shot.pxref"
        if saved:
            assert self.h.save_to(self.path)

    def __enter__(self) -> "App":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.h.session.settings.remove("plugins/enabled")
        self.h.session.settings.remove("plugins/disabled")
        self.h.close()

    def begin(self, sid: str = "s1", **args: object) -> dict:
        return self.bridge.handle("session.begin", {"session_id": sid, "project_dir": str(self.folder), **args})

    def call(self, op: str, **args: object) -> dict:
        return self.bridge.handle(op, args)

    def agent_file(self, sid: str = "s1") -> Path:
        return session_board_path(str(self.folder), sid)

    def on(self, path: Path) -> bool:
        current = self.h.session.scene_path
        return current is not None and Path(current).resolve() == Path(path).resolve()

    def listed(self) -> list[str]:
        files = self.h.service("files")
        manifest = QSettings().value("plugins/file/workspace_manifest") or "{}"
        saved = [e["path"] for e in json.loads(manifest).get("files", [])]
        return [Path(p).name for p in (*files.open_files_list(), *files.recent_files(), *saved)]


def test_starting_a_session_leaves_the_open_board_alone():
    with App("boards-start") as app:
        before = json.dumps(app.h.saved_json(app.path), sort_keys=True)
        begun = app.begin()
        assert app.on(app.path) and not app.h.session.unsaved and app.h.undo_label() != "Agent: new conversation"
        assert begun["section"] is None and not app.agent_file().exists(), "no agent board until one is needed"
        assert begun["open_board"]["name"] == "shot" and begun["open_board"]["items"] == 1
        assert not begun["open_board"]["agent_board"]
        app.bridge.refresh_marks()
        app.call("session.end", session_id="s1")
        assert not app.h.session.unsaved
        assert json.dumps(app.h.saved_json(app.path), sort_keys=True) == before


def test_starting_on_an_untitled_board_asks_nothing(monkeypatch):
    with App("boards-untitled", saved=False) as app:
        monkeypatch.setattr("pixelref.builtins.file.QMessageBox", None)  # any question would fail
        app.begin()
        assert app.h.session.scene_path is None and app.h.has(app.note)


def test_agent_boards_stay_out_of_files_recent_and_the_workspace():
    with App("boards-lists") as app:
        for sid in ("s1", "s2"):
            app.begin(sid)
            app.call("board.open", session=sid)
            assert app.on(app.agent_file(sid))
        app.h.service("files").capture_state()
        names = app.listed()
        assert "s1.pxref" not in names and "s2.pxref" not in names, names
        assert "shot.pxref" in names
        app.call("board.open", show="mine")
        assert app.on(app.path) and app.h.has(app.note), "back on the user's own board"
        names = app.listed()
        assert "s1.pxref" not in names and "s2.pxref" not in names, names


def test_older_agent_boards_in_recent_are_hidden():
    with App("boards-old") as app:
        app.begin()
        app.call("board.add", board="agent", items=[{"kind": "note", "text": "x"}])
        key = next(k for k in QSettings().allKeys() if k.endswith("recent_files") or k.endswith("recentFiles"))
        old = app.agent_file().as_posix()
        value = QSettings().value(key)
        QSettings().setValue(key, [old, *([value] if isinstance(value, str) else list(value or []))])
        assert "s1.pxref" not in [Path(p).name for p in app.h.service("files").recent_files()]


def test_unsaved_edits_survive_a_visit_to_the_agent_board(monkeypatch):
    with App("boards-visit") as app:
        monkeypatch.setattr("pixelref.builtins.file.QMessageBox", None)
        app.begin()
        app.h.run("set_attrs", app.note, {"text": "edited, not saved"})
        app.h.run("agent_bridge.show_board")
        assert app.on(app.agent_file())
        app.h.run("agent_bridge.show_board")
        assert app.on(app.path) and app.h.attr(app.note, "text") == "edited, not saved" and app.h.session.unsaved


def test_the_agent_may_change_anything_unlocked_on_the_users_board():
    with App("boards-edit") as app:
        locked = app.h.run("create_note", "keep", [900.0, 0.0])
        app.h.run("set_attrs", locked, {"locked": True})
        app.begin()
        app.h.select([])
        app.call("board.update", node=app.note, text="improved")
        assert app.h.attr(app.note, "text") == "improved" and app.h.undo_label().startswith("Agent:")
        app.h.undo()
        assert app.h.attr(app.note, "text") == "my idea", "one undo step"
        for op, args in (("board.update", {"node": locked, "text": "x"}), ("board.remove", {"nodes": [locked]}),
                         ("board.move", {"nodes": [locked], "dx": 50}),
                         ("board.run", {"command": "set_attrs", "args": [locked, {"text": "x"}]})):
            with raises(BoardError):
                app.call(op, **args)
            assert app.h.has(locked) and app.h.attr(locked, "text") == "keep", op
        app.call("board.remove", nodes=[app.note])
        assert not app.h.has(app.note)
        app.h.undo()
        assert app.h.has(app.note)


def test_new_items_land_clear_of_the_users_items_without_a_section():
    with App("boards-add") as app:
        app.begin()
        made = [c["name"] for c in app.call("board.add", items=[{"kind": "note", "text": t} for t in "ab"])["created"]]
        app.h.refresh()
        assert not [n for n in app.h.scene.nodes if app.h.attr(n, "agent_section")]
        boxes = [app.h.session.world_bounds(n) for n in (app.note, *made)]
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                assert a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1]
        assert app.h.undo_label() == "Agent: add 2 items" and app.on(app.path)


def test_the_agent_board_is_written_in_the_background_and_settles_when_shown():
    with App("boards-background") as app:
        app.begin()
        long = "# Plan\n\n" + "\n\n".join(f"Paragraph {i}: " + "words " * 60 for i in range(12))
        made = [app.call("board.add", board="agent", items=[{"kind": "markdown", "markdown": long, "title": t}])
                ["created"][0]["name"] for t in ("One", "Two", "Three", "Four", "Five")]
        assert app.on(app.path) and len(app.h.scene.nodes) == 1 and not app.h.session.unsaved
        items = app.call("board.list", board="agent")["items"]
        assert {i["name"] for i in items} >= set(made)
        with raises(BoardError):
            app.call("board.snapshot", board="agent")
        app.call("board.open", session="s1")
        app.h.refresh()
        boxes = [app.h.session.world_bounds(n) for n in made]
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                assert a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1]
        # Changes made here are there when the agent next works on it in the background.
        app.h.run("set_attrs", made[0], {"title": "Renamed"})
        app.call("board.open", show="mine")
        app.call("board.add", board="agent", items=[{"kind": "note", "text": "later"}])
        app.call("board.open", session="s1")
        assert app.h.attr(made[0], "title") == "Renamed"
        assert "later" in [app.h.attrs(n).get("text") for n in app.h.scene.nodes]


def test_feedback_on_the_users_board_is_only_what_they_marked():
    with App("boards-feedback") as app:
        other = app.h.run("create_note", "a card", [700.0, 0.0])
        app.h.run("links.connect", app.note, other)
        app.begin()
        assert "my idea" not in app.call("context.delta", session_id="s1", selection=True)["text"]
        app.bridge.context.add_feedback_note(other, "make it red")
        assert "make it red" in app.call("context.delta", session_id="s1", selection=True)["text"]


def test_the_agent_hears_when_another_board_is_opened():
    with App("boards-told") as app:
        app.begin()
        assert "shot" not in app.call("context.delta", session_id="s1", selection=True)["text"]
        app.h.run("file.new")
        app.h.run("create_note", "x", [0.0, 0.0])
        assert app.h.save_to(app.folder / "second.pxref")
        assert '"second"' in app.call("context.delta", session_id="s1", selection=True)["text"]
        assert "second" not in app.call("context.delta", session_id="s1", selection=True)["text"], "told once"


def test_a_big_board_is_listed_in_parts():
    with App("boards-big") as app:
        for i in range(230):
            app.h.create("annotation_text", f"T{i}", translate=[300.0 * i, 500.0])
        app.begin()
        first = app.call("board.list")
        assert len(first["items"]) == 200 and "offset 200" in first["more"]
        rest = app.call("board.list", offset=200)
        assert len(rest["items"]) == 31 and "more" not in rest


def test_your_own_board_cannot_be_promoted_as_the_agent_board():
    with App("boards-promote") as app:
        app.begin()
        for command in ("agent_bridge.save_to_project", "agent_bridge.add_to_library"):
            with raises(Exception):
                app.h.run(command)
        assert app.on(app.path)


def test_the_panel_button_goes_there_and_back():
    from pixelref.builtins.agent_panel import ui as panel_ui  # noqa: F401

    with App("boards-button") as app:
        app.h.session.plugins.set_enabled("agent_panel", True)
        controller = app.h.service("agent_panel").controller
        app.begin()
        controller.session_id = "s1"
        app.h.run("agent_panel.agent_board")
        assert app.on(app.agent_file())
        app.h.run("agent_panel.agent_board")
        assert app.on(app.path)


def test_the_board_button_keeps_its_label_in_a_narrow_panel():
    from PySide6.QtCore import Qt

    from pixelref.builtins.agent_panel import ui as panel_ui
    from pixelref.core.settings import MemorySettings

    controller = panel_ui.AgentPanelController(MemorySettings(), command_builder=lambda **_k: ["x"],
                                               process_factory=lambda *_a, **_k: None, which=lambda name: name)
    panel = panel_ui.AgentPanel(controller, board_actions={"toggle_board": lambda: None})
    try:
        panel.show_board_state(True, True, "shot.pxref")
        assert panel.board_button.text() == "Back to my board" and "shot.pxref" in panel.board_button.toolTip()
        full, compact, _height = panel.button_row._needed()
        for width, board, others in ((full, True, True), (full - 1, True, False), (compact, False, False)):
            panel.button_row.fit(width)
            styles = [b.toolButtonStyle() == Qt.ToolButtonTextBesideIcon
                      for b in (panel.board_button, panel.new_button)]
            assert styles == [board, others], width
        panel.show_board_state(False, False)
        assert panel.board_button.text() == "Agent board" and not panel.board_button.isEnabled()
    finally:
        controller.shutdown()
        panel.deleteLater()
