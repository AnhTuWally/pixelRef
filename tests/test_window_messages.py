"""Messages between pixelRef windows when the other window is busy: nobody waits for ever."""

from __future__ import annotations

import secrets
import sys
import threading
import time

from harness import APP, skip, tmp_dir

from pixelref.builtins.file.windows import WindowRegistry, parse_message
from pixelref.ui import single_instance


def _listener(name: str, got: list) -> single_instance.Listener:
    listener = single_instance.Listener(got.append, name, parse=parse_message)
    assert listener.start()
    return listener


def _in_time(call, seconds: float = 6.0):
    """What ``call`` returns, which must be soon (a thread, so that a hang fails instead of hanging)."""
    out: list = []
    thread = threading.Thread(target=lambda: out.append(call()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert out, "still waiting for the other window"
    return out[0]


def test_a_busy_window_is_seen_at_once_and_a_message_it_does_not_read_is_taken_back():
    got: list = []
    name = f"pixelRef-test-{secrets.token_hex(4)}"
    listener = _listener(name, got)
    try:
        started = time.monotonic()  # no events run here: the window is busy
        assert _in_time(lambda: single_instance.is_listening(name))
        assert time.monotonic() - started < 1.0
        if sys.platform != "win32":
            return skip("a socket keeps the message for later: nothing waits")
        assert _in_time(lambda: single_instance.send(b'{"do": "quit"}\n', name, timeout=0.4)) is False
        for _ in range(20):
            APP.processEvents()
            time.sleep(0.01)
        assert got == [], "told that it failed, so it must not happen later"
    finally:
        listener.close()
    assert not single_instance.is_listening(f"{name}-nobody")


def test_messages_arrive_also_after_somebody_only_looked():
    got: list = []
    name = f"pixelRef-test-{secrets.token_hex(4)}"
    listener = _listener(name, got)
    try:
        assert single_instance.is_listening(name)
        result: list = []
        long = {"do": "show", "board": "x" * 200_000}
        for message in ({"do": "ping"}, long):
            payload = single_instance.json.dumps(message).encode() + b"\n"
            thread = threading.Thread(target=lambda p=payload: result.append(single_instance.send(p, name)), daemon=True)
            thread.start()
            end = time.monotonic() + 5
            while (thread.is_alive() or message not in got) and time.monotonic() < end:
                APP.processEvents()
                time.sleep(0.005)
        assert result == [True, True] and got == [{"do": "ping"}, long]
    finally:
        listener.close()


def test_two_windows_that_look_for_each_other_at_the_same_moment_both_go_on():
    """Neither runs its event loop meanwhile, as in two windows that refresh their Files panel at once."""
    folder = tmp_dir()
    pair = [WindowRegistry(folder, "t", lambda _pid, _token: True) for _ in range(2)]
    listeners = [_listener(WindowRegistry.address(r.id), []) for r in pair]
    try:
        for registry in pair:
            registry.publish(boards=[], quit=False, main=False)
        found: dict[int, list] = {}
        threads = [threading.Thread(target=lambda n=n, r=r: found.update({n: r.others()}), daemon=True)
                   for n, r in enumerate(pair)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(6)
        assert [[r["id"] for r in found.get(n, [])] for n in (0, 1)] == [[pair[1].id], [pair[0].id]]
    finally:
        for listener in listeners:
            listener.close()
