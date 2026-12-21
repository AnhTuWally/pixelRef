"""Earlier agent sessions (builtins/agent_panel/history.py and history_view.py): kept per project folder,
merged with Claude Code's own transcripts, read back, resumed and forgotten."""

from __future__ import annotations

import json
import os
from pathlib import Path

from harness import APP, TMP  # noqa: F401  (APP: the Qt application the dialog needs)

from pixelref.builtins.agent_panel import history as hist
from pixelref.builtins.agent_panel.history_view import SessionsDialog, describe, session_html
from pixelref.core.settings import MemorySettings


def transcript(folder, session_id: str, lines: list[dict]) -> None:  # noqa: ANN001
    directory = hist.claude_projects_dir() / hist.project_key(str(folder))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{session_id}.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n",
                                                   encoding="utf-8")


def setup(name: str):  # noqa: ANN201
    os.environ["CLAUDE_CONFIG_DIR"] = str(TMP / f"claude-{name}")
    folder = (TMP / f"work-{name}").resolve()
    folder.mkdir(exist_ok=True)
    return folder


CONVERSATION = [
    {"type": "user", "timestamp": "2026-12-18T09:00:00Z",
     "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
    {"type": "user", "timestamp": "2026-12-18T09:00:05Z",
     "message": {"role": "user", "content": "Lay out the architecture of the app"}},
    {"type": "assistant", "timestamp": "2026-12-18T09:00:09Z", "message": {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Reading the code first."},
        {"type": "tool_use", "name": "Read", "input": {"file_path": "/work/app.py"}}]}},
    {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "..."}]}},
    {"type": "assistant", "isSidechain": True, "message": {"role": "assistant",
                                                           "content": [{"type": "text", "text": "subagent"}]}},
    {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Done: 13 cards."}]}},
]


def test_history_records_merges_and_reads_back():
    folder = setup("record")
    settings = MemorySettings()
    history = hist.SessionHistory(settings)
    history.started({"session_id": "aaa", "name": "work 09:00", "project_dir": str(folder)})
    history.recap("aaa", "Decided: three rows.")
    history.ended({"session_id": "aaa", "project_dir": str(folder), "exit_code": 0})
    again = history.started({"session_id": "aaa", "name": "ignored", "project_dir": str(folder) + "/"})
    assert again["runs"] == 2 and again["name"] == "work 09:00" and again["running"]
    history.started({"session_id": "bbb", "name": "fork", "project_dir": str(folder), "resume": "aaa", "fork": True})
    history.stop_all()
    transcript(folder, "aaa", CONVERSATION)
    transcript(folder, "ccc", [{"type": "summary", "summary": "Fixing the snapshot tool"},
                               {"type": "user", "message": {"role": "user", "content": "fix it"}}])

    listed = history.sessions(str(folder))
    ids = [e["session_id"] for e in listed]
    assert set(ids) == {"aaa", "bbb", "ccc"}
    by_id = {e["session_id"]: e for e in listed}
    assert by_id["aaa"]["title"] == "Lay out the architecture of the app" and by_id["aaa"]["recap"]
    assert by_id["aaa"]["source"] == "pixelref" and by_id["ccc"]["source"] == "claude"
    assert by_id["ccc"]["title"] == "Fixing the snapshot tool"
    assert by_id["bbb"]["forked_from"] == "aaa" and "transcript" not in by_id["bbb"]
    assert not any(e.get("running") for e in listed)
    assert [e["session_id"] for e in history.sessions(str(folder), outside=False)] == ["bbb", "aaa"]

    read = hist.read_transcript(by_id["aaa"]["transcript"])
    assert [m["role"] for m in read["messages"]] == ["user", "assistant", "tool", "assistant"]
    assert read["messages"][2]["text"] == "Read: /work/app.py" and read["messages"][0]["time"] > 0
    assert read["title"] == "Lay out the architecture of the app"
    short = hist.read_transcript(by_id["aaa"]["transcript"], limit=2)
    assert short["more"] == 2 and len(short["messages"]) == 2

    assert history.forget(str(folder), "bbb") and not history.forget(str(folder), "bbb")
    assert history.forget(str(folder), "aaa") and history.forget(str(folder), "ccc")
    assert history.sessions(str(folder)) == [], "forgotten, even with a transcript on disk"
    history.started({"session_id": "aaa", "project_dir": str(folder)})
    assert [e["session_id"] for e in history.sessions(str(folder))] == ["aaa"], "resumed: listed again"
    assert hist.transcript_path(str(folder), "../etc") is None


def test_sessions_window_resumes_shows_and_forgets():
    folder = setup("dialog")
    history = hist.SessionHistory(MemorySettings())
    history.started({"session_id": "aaa", "name": "first", "project_dir": str(folder)})
    history.ended({"session_id": "aaa", "project_dir": str(folder)})
    history.recap("aaa", "Recap <b>text</b>")
    transcript(folder, "aaa", CONVERSATION)
    history.started({"session_id": "run", "name": "now", "project_dir": str(folder)})
    transcript(folder, "run", CONVERSATION[:2])

    resumed, shown = [], []
    dialog = SessionsDialog(history, str(folder), resume=lambda sid, project: resumed.append((sid, project)) or True,
                            show=lambda sid: shown.append(sid) or True, can_show=lambda sid: sid == "aaa",
                            running=lambda: "run")
    try:
        assert dialog.list.count() == 2 and dialog.entries[0]["session_id"] == "run"
        assert "running" in dialog.list.item(0).text()
        assert not dialog.resume_button.isEnabled() and not dialog.forget_button.isEnabled(), "it is running"
        dialog.list.setCurrentRow(1)
        page = dialog.view.toPlainText()
        assert "Recap <b>text</b>" in page and "Done: 13 cards." in page and "Read: /work/app.py" in page
        assert dialog.show_button.isEnabled() and dialog.show_section() and shown == ["aaa"]
        assert dialog.resume() and [(s, Path(p)) for s, p in resumed] == [("aaa", Path(folder))]
        assert dialog.forget() and dialog.list.count() == 1
    finally:
        dialog.deleteLater()

    empty = SessionsDialog(hist.SessionHistory(MemorySettings()), str(TMP / "nowhere"), resume=lambda *a: True)
    try:
        assert empty.list.count() == 0 and "No earlier sessions" in empty.view.toPlainText()
        assert not empty.resume_button.isEnabled()
    finally:
        empty.deleteLater()
    assert "started outside pixelRef" in describe({"source": "claude", "started": 1.0})
    assert "wasn't found" in session_html({"session_id": "x", "title": "t"}, None)
