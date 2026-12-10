"""Utility nodes: small data nodes that live only under the hood and give wires something to do.

Each is a ``dg_node`` (nothing on the canvas). Its inputs are ordinary attributes; its outputs
are read-only attributes the evaluator writes whenever an input changes (``evaluate`` below),
so a file shows the last values and a script can read them.

* ``math``: ``a`` op ``b`` (add, subtract, multiply, divide, min, max, power, modulo)
* ``remap``: ``value`` from [in_min, in_max] to [out_min, out_max], optionally clamped
* ``condition``: ``a`` compared with ``b`` picks ``if_true`` or ``if_false``
* ``compose2`` / ``split2``: two numbers ↔ a 2D vector
* ``compose_color`` / ``split_color``: r, g, b, a ↔ a colour
* ``time``: a clock: ``frame`` (set by playing it, by ``hood.set_frame`` or by hand) and the
  ``seconds`` that frame is at ``fps`` from ``start``
"""

from __future__ import annotations

import math as _math
from typing import Any, Callable

from pixelref.plugin_api import Attr, NodeType

UTILITY_TAG = "utility"
MATH_OPS = ("add", "subtract", "multiply", "divide", "min", "max", "power", "modulo")
COMPARE_OPS = ("equal", "not_equal", "greater", "greater_or_equal", "less", "less_or_equal")


def _out(name: str, kind: str, default: Any, doc: str = "", **options: Any) -> Attr:
    return Attr(name, kind, default, readonly=True, group="Output", doc=doc, extra={"plug": "out"}, **options)


def _in(name: str, kind: str, default: Any, doc: str = "", **options: Any) -> Attr:
    return Attr(name, kind, default, group="Input", doc=doc, **options)


def _f(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _math_eval(a: dict[str, Any]) -> dict[str, Any]:
    x, y, op = _f(a.get("a")), _f(a.get("b")), a.get("op", "add")
    try:
        if op == "add":
            out = x + y
        elif op == "subtract":
            out = x - y
        elif op == "multiply":
            out = x * y
        elif op == "divide":
            out = x / y if y else 0.0
        elif op == "min":
            out = min(x, y)
        elif op == "max":
            out = max(x, y)
        elif op == "power":
            out = _math.pow(x, y) if not (x < 0 and not float(y).is_integer()) else 0.0
        elif op == "modulo":
            out = _math.fmod(x, y) if y else 0.0
        else:
            out = 0.0
    except (OverflowError, ValueError):
        out = 0.0
    if not _math.isfinite(out):
        out = 0.0
    return {"out": out}


def _remap_eval(a: dict[str, Any]) -> dict[str, Any]:
    value = _f(a.get("value"))
    in_min, in_max = _f(a.get("in_min", 0.0)), _f(a.get("in_max", 1.0))
    out_min, out_max = _f(a.get("out_min", 0.0)), _f(a.get("out_max", 1.0))
    t = (value - in_min) / (in_max - in_min) if in_max != in_min else 0.0
    if a.get("clamp", True):
        t = max(0.0, min(1.0, t))
    return {"out": out_min + t * (out_max - out_min)}


def _condition_eval(a: dict[str, Any]) -> dict[str, Any]:
    x, y, op = _f(a.get("a")), _f(a.get("b")), a.get("op", "greater")
    result = {
        "equal": x == y, "not_equal": x != y, "greater": x > y, "greater_or_equal": x >= y,
        "less": x < y, "less_or_equal": x <= y,
    }.get(op, False)
    return {"out": _f(a.get("if_true", 1.0)) if result else _f(a.get("if_false", 0.0)), "result": 1 if result else 0}


def _compose2_eval(a: dict[str, Any]) -> dict[str, Any]:
    return {"out": [_f(a.get("x")), _f(a.get("y"))]}


def _split2_eval(a: dict[str, Any]) -> dict[str, Any]:
    v = a.get("value") or [0.0, 0.0]
    return {"x": _f(v[0]), "y": _f(v[1])}


def _byte(value: Any) -> int:
    return max(0, min(255, int(round(_f(value)))))


def _compose_color_eval(a: dict[str, Any]) -> dict[str, Any]:
    return {"out": [_byte(a.get("r")), _byte(a.get("g")), _byte(a.get("b")), _byte(a.get("a", 255))]}


def _split_color_eval(a: dict[str, Any]) -> dict[str, Any]:
    v = list(a.get("value") or [0, 0, 0, 255])
    while len(v) < 4:
        v.append(255)
    return {"r": _byte(v[0]), "g": _byte(v[1]), "b": _byte(v[2]), "a": _byte(v[3])}


def _time_eval(a: dict[str, Any]) -> dict[str, Any]:
    fps = _f(a.get("fps", 24.0)) or 24.0
    return {"seconds": (int(a.get("frame", 1)) - int(a.get("start", 1))) / fps}


# type name -> (evaluate(attrs) -> {output: value}, input names)
EVALUATORS: dict[str, tuple[Callable[[dict[str, Any]], dict[str, Any]], tuple[str, ...]]] = {}


def _utility(name: str, label: str, inputs: tuple[Attr, ...], outputs: tuple[Attr, ...],
             fn: Callable[[dict[str, Any]], dict[str, Any]], doc: str) -> NodeType:
    EVALUATORS[name] = (fn, tuple(a.name for a in inputs))
    return NodeType(name=name, inherits="dg_node", label=label, attrs=inputs + outputs, doc=doc)


UTILITY_TYPES: tuple[NodeType, ...] = (
    _utility("math", "Math",
             (_in("op", "enum", "add", choices=MATH_OPS), _in("a", "float", 0.0), _in("b", "float", 0.0)),
             (_out("out", "float", 0.0, "a op b"),),
             _math_eval, "Arithmetic on two numbers: a op b"),
    _utility("remap", "Remap",
             (_in("value", "float", 0.0), _in("in_min", "float", 0.0), _in("in_max", "float", 1.0),
              _in("out_min", "float", 0.0), _in("out_max", "float", 1.0), _in("clamp", "bool", True)),
             (_out("out", "float", 0.0, "value mapped from the in range to the out range"),),
             _remap_eval, "Map a number from one range to another"),
    _utility("condition", "Condition",
             (_in("op", "enum", "greater", choices=COMPARE_OPS), _in("a", "float", 0.0), _in("b", "float", 0.0),
              _in("if_true", "float", 1.0), _in("if_false", "float", 0.0)),
             (_out("out", "float", 0.0, "if_true when a op b holds, else if_false"),
              _out("result", "flag", 0, "1 when a op b holds")),
             _condition_eval, "Compare two numbers and pick one of two values"),
    _utility("compose2", "Compose 2D",
             (_in("x", "float", 0.0), _in("y", "float", 0.0)),
             (_out("out", "float2", [0.0, 0.0]),),
             _compose2_eval, "Two numbers into a 2D vector (a position, a scale)"),
    _utility("split2", "Split 2D",
             (_in("value", "float2", [0.0, 0.0]),),
             (_out("x", "float", 0.0), _out("y", "float", 0.0)),
             _split2_eval, "A 2D vector into its two numbers"),
    _utility("compose_color", "Compose Colour",
             (_in("r", "int", 0, minimum=0, maximum=255), _in("g", "int", 0, minimum=0, maximum=255),
              _in("b", "int", 0, minimum=0, maximum=255), _in("a", "int", 255, minimum=0, maximum=255)),
             (_out("out", "color4", [0, 0, 0, 255]),),
             _compose_color_eval, "Red, green, blue and alpha (0-255) into a colour"),
    _utility("split_color", "Split Colour",
             (_in("value", "color4", [0, 0, 0, 255]),),
             (_out("r", "int", 0), _out("g", "int", 0), _out("b", "int", 0), _out("a", "int", 255)),
             _split_color_eval, "A colour into red, green, blue and alpha (0-255)"),
    _utility("time", "Time",
             (_in("frame", "int", 1, "The current frame (playing the clock advances it)"),
              _in("playing", "bool", False, "Advance the frame while the app runs"),
              _in("loop", "bool", True, "Go back to start after end"),
              _in("fps", "float", 24.0, minimum=0.1, maximum=240.0),
              _in("start", "int", 1), _in("end", "int", 100)),
             (_out("seconds", "float", 0.0, "Time of the frame from start, in seconds"),),
             _time_eval, "A clock for animating values: frame and seconds"),
)

UTILITY_NAMES = frozenset(t.name for t in UTILITY_TYPES)


def evaluate(node_type: str, attrs: dict[str, Any]) -> dict[str, Any] | None:
    entry = EVALUATORS.get(node_type)
    if entry is None:
        return None
    return entry[0](attrs)


def inputs_of(node_type: str) -> tuple[str, ...]:
    entry = EVALUATORS.get(node_type)
    return entry[1] if entry else ()
