"""Run every test without pytest: ``python tests/run_tests.py [-j N] [--shard K/N] [--exclude NAMES] [name-filter ...]``.

``-j N`` runs the test files in N processes side by side (each with its own temporary, home and Qt
folders, see ``harness.py``); ``-j 0`` uses one per CPU.
``--shard 2/4`` runs the second of four parts of the files, for CI machines that share the suite.
``--exclude a,b`` leaves out the files whose names start with ``a`` or ``b``.
(``python -m pytest tests`` works too.)

Every run deletes its temporary folder, and what runs that were killed left a day or more ago. To look at the
files of a test, set ``PIXELREF_KEEP_TEMP=1``: the folder stays and its path is printed.
"""

from __future__ import annotations

import contextlib
import faulthandler
import importlib
import inspect
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
# A test file whose process runs longer than this (in a parallel run) is stopped: every thread's stack is
# printed and the file fails, instead of the run waiting forever. The whole suite takes a few minutes.
FILE_TIMEOUT_S = 600
STOP_TIMEOUT_S = 5  # after Ctrl+C, before the test processes are killed
TEST_TIMEOUT_S = 300  # one test, in a single-process run (the default on Windows)
sys.path.insert(0, str(HERE))

import harness  # noqa: E402  (configures Qt before the test modules import it)

from pixelref import tempdirs  # noqa: E402


_MISSING = object()


class _MonkeyPatch:
    """The part of pytest's ``monkeypatch`` the tests use: ``setattr`` (object + name, or a dotted
    ``"module.attr"`` string), ``setenv`` and ``delenv``; ``undo`` puts everything back,
    and ``context`` does so for what is changed inside a ``with``."""

    def __init__(self) -> None:
        self._attrs: list[tuple[Any, str, Any]] = []
        self._env: list[tuple[str, str | None]] = []

    def setattr(self, target: Any, name: Any = _MISSING, value: Any = _MISSING) -> None:
        if isinstance(target, str) and value is _MISSING:
            value = name
            module_path, _, name = target.rpartition(".")
            parts = module_path.split(".")
            target = importlib.import_module(parts[0])
            for i, part in enumerate(parts[1:], 1):
                try:
                    target = getattr(target, part)
                except AttributeError:
                    target = importlib.import_module(".".join(parts[: i + 1]))
        self._attrs.append((target, name, getattr(target, name, _MISSING)))
        setattr(target, name, value)

    def setenv(self, name: str, value: str) -> None:
        self._env.append((name, os.environ.get(name)))
        os.environ[name] = str(value)

    def delenv(self, name: str, raising: bool = True) -> None:
        if name not in os.environ and raising:
            raise KeyError(name)
        self._env.append((name, os.environ.get(name)))  # also when absent: the test may lead to it being set
        os.environ.pop(name, None)

    @contextlib.contextmanager
    def context(self) -> Iterator[_MonkeyPatch]:
        inner = _MonkeyPatch()
        try:
            yield inner
        finally:
            inner.undo()

    def undo(self) -> None:
        for target, name, old in reversed(self._attrs):
            if old is _MISSING:
                delattr(target, name)
            else:
                setattr(target, name, old)
        for name, old in reversed(self._env):
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old
        self._attrs.clear()
        self._env.clear()


def _jobs(argv: list[str]) -> tuple[int, list[str]]:
    """``-j N`` / ``-jN`` / ``--jobs N`` out of the arguments."""
    jobs, rest, it = 1, [], iter(argv)
    for arg in it:
        if arg in ("-j", "--jobs"):
            jobs = int(next(it, "0"))
        elif arg.startswith("-j") and arg[2:].isdigit():
            jobs = int(arg[2:])
        else:
            rest.append(arg)
    if jobs <= 0:
        jobs = os.cpu_count() or 1
    return jobs, rest


def _option(argv: list[str], name: str) -> tuple[str | None, list[str]]:
    """``name VALUE`` out of the arguments."""
    if name not in argv:
        return None, argv
    index = argv.index(name)
    if index + 1 >= len(argv):
        raise SystemExit(f"{name} needs a value")
    return argv[index + 1], argv[:index] + argv[index + 2:]


def shard(files: list[Path], part: str) -> list[Path]:
    """Part ``K/N`` of the files: every file is in exactly one part, and the parts are about equally big."""
    which, _, count = part.partition("/")
    if not (which.isdigit() and count.isdigit() and 1 <= int(which) <= int(count)):
        raise SystemExit(f"--shard wants K/N with 1 <= K <= N, not {part!r}")
    parts: list[list[Path]] = [[] for _ in range(int(count))]
    sizes = [0] * int(count)
    for path in sorted(files, key=lambda f: (-f.stat().st_size, f.name)):
        smallest = sizes.index(min(sizes))
        parts[smallest].append(path)
        sizes[smallest] += path.stat().st_size
    return sorted(parts[int(which) - 1])


def _annotate(label: str, output: list[str]) -> None:
    """On GitHub: show a failed test, with the end of its traceback, on the run's page. Its log needs a
    sign-in, and a step that may fail shows green. GitHub keeps the first 10 of a step."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    start = next((i for i, line in enumerate(output) if line.startswith(f"FAIL  {label}  (")), None)
    tail: list[str] = []
    for line in output[start + 1:] if start is not None else output:
        if start is not None and line.startswith(("PASS  ", "FAIL  ", "SKIP  ")):
            break
        tail.append(line)
    text = "\n".join([label, *tail[-15:]])
    print("::error title=Failed test::" + text.replace("%", "%25").replace("\r", "").replace("\n", "%0A"), flush=True)


def _stop(processes: list[subprocess.Popen]) -> None:
    """End test processes. Ctrl+C reaches them too: they get a moment to clean up by themselves."""
    deadline = time.monotonic() + STOP_TIMEOUT_S
    for process in processes:
        try:
            process.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _parallel(jobs: int, filters: list[str], files: list[Path]) -> int:
    """Run each test file in a process of its own, ``jobs`` at a time (biggest files first, so the
    long ones don't end up last). Each writes to a file of its own: a pipe nobody reads would stall it."""
    queue = sorted(files, key=lambda f: f.stat().st_size, reverse=True)
    running: list[tuple[subprocess.Popen, Any, str]] = []
    passed = total = skipped = 0
    failed: list[str] = []
    began = time.perf_counter()
    folder = tempdirs.TempFolder(tempdirs.TESTS)  # everything goes with it, also what a killed file left
    scratch = str(folder.path)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    if sys.platform != "darwin":  # its temp paths are already nearly as long as a socket's may be
        env.update(TEMP=scratch, TMP=scratch, TMPDIR=scratch)

    def start(path: Path) -> None:
        log = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
        args = [sys.executable, str(Path(__file__).resolve()), "--files", path.stem, *filters]
        running.append((subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, env=env), log, path.stem))

    try:
        while queue or running:
            while queue and len(running) < jobs:
                start(queue.pop(0))
            time.sleep(0.05)
            for entry in [e for e in running if e[0].poll() is not None]:
                running.remove(entry)
                process, log, stem = entry
                log.seek(0)
                output = log.read()
                log.close()
                lines = output.splitlines()
                print("\n".join(line for line in lines if not line.endswith(" passed in ")
                                and " passed in " not in line), flush=True)
                passed += sum(1 for line in lines if line.startswith("PASS  "))
                skipped += sum(1 for line in lines if line.startswith("SKIP  "))
                total += sum(1 for line in lines if line.startswith(("PASS  ", "FAIL  ")))
                before = len(failed)
                failed.extend(line[6:].rsplit("  (", 1)[0] for line in lines if line.startswith("FAIL  "))
                if any(line.startswith("Timeout (") for line in lines):  # faulthandler stopped it, see above
                    failed.append(f"{stem} (stopped after {FILE_TIMEOUT_S}s; the stacks are printed above)")
                elif process.returncode not in (0, 1):
                    failed.append(f"{stem} (its process exited with code {process.returncode})")
                for label in failed[before:]:
                    _annotate(label, lines)
    finally:
        _stop([process for process, _log, _stem in running])  # only after Ctrl+C or an error here
        for _process, log, _stem in running:
            log.close()
        for problem in folder.remove():
            print(f"WARNING: a temporary test folder could not be deleted: {problem}", flush=True)
        if folder.kept:
            print(f"Kept ({tempdirs.KEEP_VARIABLE}): {scratch}", flush=True)
    print(f"\n{passed}/{total} passed{_skips(skipped)} in {time.perf_counter() - began:.1f}s ({jobs} at a time)")
    for label in failed:
        print(f"  failed: {label}")
    return 1 if failed else 0


def _skips(count: int) -> str:
    return f", {count} skipped" if count else ""


def main(argv: list[str]) -> int:
    jobs, argv = _jobs(argv)
    part, argv = _option(argv, "--shard")
    exclude, argv = _option(argv, "--exclude")
    only = None
    if "--files" in argv:
        index = argv.index("--files")
        only = set(argv[index + 1].split(","))
        argv = argv[:index] + argv[index + 2:]
    filters = [a for a in argv if not a.startswith("-")]
    files = [p for p in sorted(HERE.glob("test_*.py")) if only is None or p.stem in only]
    if exclude:
        files = [f for f in files if not f.stem.startswith(tuple(exclude.split(",")))]
    if part:
        files = shard(files, part)
    # Only files with a test the filters select (a filter can name a module or a test): a filtered
    # run doesn't import, or depend on the imports of, every other test file.
    files = [f for f in files if not filters or any(flt in f.stem or flt in f.read_text(encoding="utf-8")
                                                    for flt in filters)]
    if not files:
        print("No test matches " + " ".join(filters or argv))
        return 1
    if jobs > 1 and only is None:
        return _parallel(min(jobs, len(files)) or 1, filters, files)
    if only is not None:  # one file of a parallel run: never hang it (stacks go to its log)
        faulthandler.dump_traceback_later(FILE_TIMEOUT_S, exit=True)
    tests = []
    failed = []
    for path in files:
        try:
            module = importlib.import_module(path.stem)
        except Exception:  # noqa: BLE001  (a file that can't be imported fails; the others still run)
            failed.append(f"{path.stem} (could not be imported)")
            print(f"FAIL  {path.stem} (could not be imported)", flush=True)
            traceback.print_exc()
            continue
        for name in sorted(vars(module)):
            fn = getattr(module, name)
            if name.startswith("test_") and callable(fn):
                if not filters or any(f in f"{path.stem}.{name}" for f in filters):
                    tests.append((f"{path.stem}.{name}", fn))
    skipped = 0
    began = time.perf_counter()
    for label, fn in tests:
        scratch = None
        patcher = None
        t0 = time.perf_counter()
        if only is None:  # one process runs everything: never let one test (a stray modal dialog…) hang it
            faulthandler.dump_traceback_later(TEST_TIMEOUT_S, exit=True)
        try:
            # A test may ask for pytest's ``tmp_path`` fixture (a fresh folder, removed afterwards) or a
            # small stand-in for ``monkeypatch`` (undone afterwards).
            params = inspect.signature(fn).parameters
            kwargs: dict[str, Any] = {}
            if "tmp_path" in params:
                scratch = harness.tmp_dir()
                kwargs["tmp_path"] = scratch
            if "monkeypatch" in params and params["monkeypatch"].default is inspect.Parameter.empty:
                patcher = _MonkeyPatch()
                kwargs["monkeypatch"] = patcher
            with harness.isolated():
                fn(**kwargs)
            print(f"PASS  {label}  ({time.perf_counter() - t0:.2f}s)", flush=True)
        except unittest.SkipTest as reason:
            skipped += 1
            print(f"SKIP  {label}  ({reason})", flush=True)
        except Exception:  # noqa: BLE001
            failed.append(label)
            print(f"FAIL  {label}  ({time.perf_counter() - t0:.2f}s)", flush=True)
            traceback.print_exc()
        finally:
            if only is None:
                faulthandler.cancel_dump_traceback_later()
            if patcher is not None:
                patcher.undo()
            if scratch is not None and not tempdirs.keeping():
                shutil.rmtree(scratch, ignore_errors=True)  # what stays goes with harness.TMP, or is reported
    ran = len(tests) - skipped + sum(1 for label in failed if label.endswith("(could not be imported)"))
    print(f"\n{ran - len(failed)}/{ran} passed{_skips(skipped)} in {time.perf_counter() - began:.1f}s")
    for label in failed:
        print(f"  failed: {label}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
