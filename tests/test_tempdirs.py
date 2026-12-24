"""Temporary folders: test runs delete theirs, and a sweep deletes what killed ones left (never in the real
temp folder here: every test has a temp folder of its own)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness import ROOT, needs, tmp_dir

from pixelref import tempdirs

DAY = 24 * 3600
TESTS = str(ROOT / "tests")


def make_old(path: Path, age_s: float = 2 * DAY) -> Path:
    """The folder and everything in it was last changed ``age_s`` ago."""
    when = time.time() - age_s
    for folder, _folders, files in os.walk(path, topdown=False):
        for name in files:
            os.utime(Path(folder) / name, (when, when))
        os.utime(folder, (when, when))
    return path


def left_by_a_killed_run(root: Path, prefix: str = tempdirs.TESTS, age_s: float = 2 * DAY) -> Path:
    folder = tempdirs.TempFolder(prefix, root)
    (folder.path / "sub").mkdir()
    (folder.path / "sub" / "board.pxref").write_text("x")
    folder._lock.close()  # what the system does when the process ends
    return make_old(folder.path, age_s)


def python(code: str, temp: Path, **env: str) -> subprocess.CompletedProcess:
    full = {**os.environ, "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp), "PYTHONIOENCODING": "utf-8", **env}
    if "PIXELREF_KEEP_TEMP" not in env:
        full.pop("PIXELREF_KEEP_TEMP", None)
    code = f"import sys; sys.path[:0] = [{TESTS!r}, {str(ROOT)!r}]\n{code}"
    return subprocess.run([sys.executable, "-c", code], env=full, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


# ---- Runs delete their folder ------------------------------------------------------------------

# An open App: its settings changed, its library's database is open, and the current folder is in the temp folder.
APP_OPEN = ("import harness; h = harness.make(); h.add_image('a', 0, 0); assert harness.TMP in __import__('pathlib')"
            ".Path.cwd().parents, 'the case this is about'\n")
# run_tests.py itself, on a test file made for this.
RUN_FILE = """
import run_tests, pathlib, tempfile
where = pathlib.Path(tempfile.mkdtemp()); sys.path.insert(0, str(where)); run_tests.HERE = where
(where / "test_made_up.py").write_text('''
import harness
def test_it(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    h = harness.make()
    {last}
''')
raise SystemExit(run_tests.main([]))
"""


def test_every_run_deletes_its_folder_however_it_ends():
    parallel = "import run_tests; "
    interrupted = ("run_tests.STOP_TIMEOUT_S = 0; sleep = run_tests.time.sleep; end = run_tests.time.monotonic() + 3\n"
                   "def stop(s):\n    if run_tests.time.monotonic() > end:\n        run_tests.time.sleep = sleep  # once\n"
                   "        raise KeyboardInterrupt\n    sleep(s)\nrun_tests.time.sleep = stop\n")
    cases = {  # name: (code, what the exit code must be, or None for any failure; what it prints)
        "only imported": ("import harness", 0, ""),
        "Qt imported first": ("import PySide6.QtWidgets, harness", 0, ""),
        "app closed": (APP_OPEN + "h.close()", 0, ""),
        "app left open": (APP_OPEN, 0, ""),
        "exception": (APP_OPEN + "raise RuntimeError('broken')", 1, "broken"),
        "Ctrl+C": (APP_OPEN + "raise KeyboardInterrupt", None, "KeyboardInterrupt"),
        "passing test": (RUN_FILE.replace("{last}", "h.close()"), 0, "1/1 passed"),
        "failing test": (RUN_FILE.replace("{last}", "assert False, 'on purpose'"), 1, "0/1 passed"),
        "parallel": (parallel + "raise SystemExit(run_tests.main(['-j', '2', 'test_groups', 'test_release_sums']))",
                     0, "(2 at a time)"),
        "parallel, Ctrl+C": (parallel + interrupted + "run_tests.main(['-j', '2', 'test_kernel', 'test_canvas'])",
                             None, "KeyboardInterrupt"),
    }

    def run(case: tuple) -> tuple[subprocess.CompletedProcess, list[str]]:
        temp = tmp_dir()
        return python(case[0], temp), names(temp)

    with ThreadPoolExecutor(3) as pool:
        for name, case, (done, left) in zip(cases, cases.values(), pool.map(run, cases.values())):
            said = done.stdout + done.stderr
            assert (done.returncode != 0 if case[1] is None else done.returncode == case[1]), (name, done.returncode, said[-2000:])
            assert case[2] in said, (name, said[-2000:])
            assert left == [], (name, left, said[-2000:])
            assert "could not be deleted" not in said, (name, said[-2000:])


def test_the_folder_can_be_kept():
    temp = tmp_dir()
    done = python("import harness; harness.make_png('a.png', 4, 4)", temp, PIXELREF_KEEP_TEMP="1")
    [folder] = temp.iterdir()
    assert (folder / "a.png").exists() and str(folder.name) in done.stderr, done.stderr
    make_old(folder)
    assert tempdirs.sweep(root=temp) == ([], []) and folder.exists(), "kept for whoever asked for it"


def test_a_killed_run_is_cleaned_up_by_one_a_day_later():
    temp = tmp_dir()
    assert python(APP_OPEN + "import os; os._exit(3)", temp).returncode == 3
    [folder] = temp.iterdir()
    python("import harness", temp)
    assert names(temp) == [folder.name], "too recent"
    make_old(folder)
    done = python("import harness", temp)
    assert names(temp) == [] and "Deleted 1 old temporary folder" in done.stderr, done.stderr


@needs(os.name == "nt", "only Windows refuses to delete an open file")
def test_what_cannot_be_deleted_is_reported():
    folder = tempdirs.TempFolder(tempdirs.TESTS, tmp_dir())
    (folder.path / "other.txt").write_text("x")
    with open(folder.path / "held.txt", "w"):
        problems = folder.remove()
    assert len(problems) == 1 and "held.txt" in problems[0], problems
    assert names(folder.path) == [tempdirs.IN_USE, "held.txt"], "the rest is gone, and it is still marked"
    make_old(folder.path)
    assert tempdirs.sweep(root=folder.path.parent) == ([folder.path], [])


def test_read_only_files_are_deleted():
    folder = tempdirs.TempFolder(tempdirs.TESTS, tmp_dir())
    (folder.path / "sub").mkdir()
    (folder.path / "sub" / "locked.txt").write_text("x")
    os.chmod(folder.path / "sub" / "locked.txt", 0o444)
    os.chmod(folder.path / "sub", 0o555)
    assert folder.remove() == [] and not folder.path.exists()


# ---- The sweep ---------------------------------------------------------------------------------


def test_the_sweep_deletes_only_old_folders_of_ours():
    root = tmp_dir()
    old = [left_by_a_killed_run(root), left_by_a_killed_run(root, tempdirs.UI)]
    recent = [left_by_a_killed_run(root, age_s=0), left_by_a_killed_run(root, tempdirs.UI, age_s=DAY - 600)]
    touched = left_by_a_killed_run(root)  # old, but something deep in it changed just now
    os.utime(touched / "sub" / "board.pxref")
    others = ["claude", "blender_a1b2c3", "pixelref-agent-user", "pixelref_onboarding_abcdefgh", "pixelref_tests_my own notes",
              "pixelref_tests_", "my_pixelref_tests_abcdefgh", "tmpabcdefgh"]
    for name in others:
        (root / name).mkdir()
        (root / name / "work.blend").write_text("x")
        make_old(root / name)
    file = root / "pixelref_tests_filefile"
    file.write_text("a file, not a folder")
    os.utime(file, (time.time() - 2 * DAY,) * 2)
    inner = left_by_a_killed_run(root / "claude")  # ours by name, but not directly in the temp folder
    before = set(names(root))
    removed, problems = tempdirs.sweep(root=root)
    assert set(removed) == set(old) and problems == []
    assert set(names(root)) == before - {p.name for p in old}
    assert inner.exists() and all((root / name / "work.blend").exists() for name in others)
    assert all((p / "sub" / "board.pxref").exists() for p in [*recent, touched])


def test_the_sweep_leaves_a_folder_in_use_by_another_run():
    root = tmp_dir()
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from pixelref import tempdirs\n"
            "folder = tempdirs.TempFolder(sys.argv[2], sys.argv[3]); print(folder.path, flush=True); sys.stdin.read()")
    for prefix in (tempdirs.TESTS, tempdirs.UI):
        other = subprocess.Popen([sys.executable, "-c", code, str(ROOT), prefix, str(root)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True)
        try:
            folder = make_old(Path(other.stdout.readline().strip()))
            assert tempdirs.sweep(root=root) == ([], []) and folder.exists(), "still running, for days"
        finally:
            other.kill()
            other.communicate()
        assert tempdirs.sweep(root=root) == ([folder], []), "killed"


def test_folders_of_versions_that_marked_none():
    root = tmp_dir()
    for name in ("pixelref_tests_abcdefgh", "pixelref_ui_abcdefgh"):
        (root / name).mkdir()
        make_old(root / name)
    # No test run takes a day, but such a pixelRef may have been open for longer and still need its icons.
    assert tempdirs.sweep(root=root) == ([root / "pixelref_tests_abcdefgh"], [])


def link(path: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(path))  # needs no rights, unlike a symbolic link
    else:
        path.symlink_to(target, target_is_directory=True)


def test_links_and_junctions_are_not_followed():
    root, precious = tmp_dir(), tmp_dir()
    (precious / "work.blend").write_text("x")
    make_old(precious)
    link(root / "pixelref_tests_abcdefgh", precious)  # named like one of ours
    folder = left_by_a_killed_run(root)
    link(folder / "sub" / "link", precious)  # inside one of ours
    removed, problems = tempdirs.sweep(root=root, max_age_s=-60)  # whatever the age of the links
    assert removed == [folder] and problems == []
    assert names(root) == ["pixelref_tests_abcdefgh"]
    assert (precious / "work.blend").read_text() == "x"
