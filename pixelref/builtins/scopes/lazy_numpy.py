"""``np``: numpy, imported the first time it is used.

The scopes are set up at every start, but importing numpy takes about a tenth of a second and only
a board with a scope on it, or an open Scopes panel, needs it.
"""

from __future__ import annotations

from typing import Any


class _LazyNumpy:
    def __getattr__(self, name: str) -> Any:  # only for names not looked up before
        import numpy

        value = getattr(numpy, name)
        setattr(self, name, value)
        return value


np: Any = _LazyNumpy()
