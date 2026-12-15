"""Headless geometry and layout engine for ``doc_stack`` visual documents."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pixelref.plugin_api import xform

STACK = "doc_stack"
DIRECTIONS = ("vertical", "horizontal")
CHROMES = ("seamless", "rail", "card", "page")
FIT_MODES = ("width", "height", "shrink", "none")
ALIGNS = ("start", "center", "end", "stretch")

DEFAULT_WIDTH = 560.0
MIN_WIDTH = 140.0
DEFAULT_ROW_HEIGHT = 240.0
MIN_ROW_HEIGHT = 60.0
DEFAULT_GAP = 12.0
HEADER_H = 30.0
RAIL_PAD = 14.0
COLLAPSED_PILL_H = 36.0
COLLAPSED_PILL_MIN_W = 160.0
EMPTY_STACK_H = 56.0

Measurer = Callable[[Any], list[float] | None]


def stack_children(scene: Any, stack_name: str) -> list[str]:
    """Return child node names in visual top-to-bottom / left-to-right reading order.

    ``Outliner`` and ``move_nodes`` both iterate ``reversed(scene.children_of(parent))``
    front-most first, so stacks use that exact order to stay consistent everywhere.
    """
    result: list[str] = []
    for name in reversed(scene.children_of(stack_name)):
        if not scene.has(name):
            continue
        if scene.get_node(name).node_type == "link":
            continue
        result.append(name)
    return result


def chrome_insets(attrs: dict[str, Any]) -> tuple[float, float, float, float]:
    """Return ``(left, top, right, bottom)`` inner insets for ``doc_stack``."""
    chrome = str(attrs.get("chrome", "seamless"))
    if chrome not in CHROMES:
        chrome = "seamless"
    pad = max(0.0, float(attrs.get("padding", 0.0)))
    show_header = bool(attrs.get("show_header", False))
    has_title = bool(str(attrs.get("title", "") or "").strip())

    if chrome == "seamless":
        top_h = HEADER_H if show_header else 0.0
        return (pad, pad + top_h, pad, pad)
    if chrome == "rail":
        top_h = HEADER_H if show_header else 0.0
        return (max(RAIL_PAD, pad), pad + top_h, pad, pad)
    if chrome == "card":
        p = max(16.0, pad)
        top_h = HEADER_H if (show_header or has_title) else 0.0
        return (p, p + top_h, p, p)
    # chrome == "page"
    p = max(32.0, pad)
    top_h = HEADER_H if (show_header or has_title) else 0.0
    return (p, p + top_h, p, p)


def pill_layout(attrs: dict[str, Any]) -> tuple[float, float]:
    """Return compact collapsed pill ``(width, height)`` for a collapsed stack."""
    title = str(attrs.get("title", "") or "").strip() or "Stack"
    text_w = min(280.0, max(96.0, len(title) * 8.5 + 48.0))
    width = max(COLLAPSED_PILL_MIN_W, min(float(attrs.get("width", DEFAULT_WIDTH)), text_w + 32.0))
    return (width, COLLAPSED_PILL_H)


def stack_bounds(attrs: dict[str, Any]) -> list[float]:
    """Compute local bounds ``[0, 0, w, h]`` for a ``doc_stack`` node."""
    if bool(attrs.get("collapsed", False)):
        pw, ph = pill_layout(attrs)
        return [0.0, 0.0, pw, ph]
    cs = attrs.get("computed_size")
    if isinstance(cs, (list, tuple)) and len(cs) == 2:
        w = max(MIN_WIDTH, float(cs[0]))
        h = max(32.0, float(cs[1]))
        return [0.0, 0.0, w, h]
    w = max(MIN_WIDTH, float(attrs.get("width", DEFAULT_WIDTH)))
    return [0.0, 0.0, w, EMPTY_STACK_H]


def _measure_node(session: Any, name: str, measurer: Measurer | None) -> list[float]:
    node = session.scene.get_node(name)
    if node.node_type == STACK:
        return stack_bounds(node.attrs)
    if measurer is not None:
        try:
            res = measurer(node)
        except Exception:
            res = None
        if isinstance(res, (list, tuple)) and len(res) == 4:
            return [float(res[0]), float(res[1]), max(1.0, float(res[2])), max(1.0, float(res[3]))]
    lb = session.local_bounds(name)
    if lb and len(lb) == 4:
        return [float(lb[0]), float(lb[1]), max(1.0, float(lb[2])), max(1.0, float(lb[3]))]
    return [0.0, 0.0, 120.0, 48.0]


def _child_parent_rect(session: Any, name: str, measurer: Measurer | None) -> tuple[list[float], list[float]]:
    """Return ``(local_bounds, parent_space_rect)`` for a child node."""
    node = session.scene.get_node(name)
    lb = _measure_node(session, name, measurer)
    mat = xform.local_matrix(node.attrs)
    pr = mat.map_rect(lb)
    return lb, [float(pr[0]), float(pr[1]), max(1.0, float(pr[2])), max(1.0, float(pr[3]))]


def _differs(a: Any, b: Any, tol: float = 1e-4) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) > tol
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b):
        return any(_differs(x, y, tol=tol) for x, y in zip(a, b))
    return a != b


def _set_node_attrs(session: Any, name: str, updates: dict[str, Any]) -> None:
    if not updates:
        return
    node = session.scene.get_node(name)
    changed: dict[str, Any] = {}
    for k, v in updates.items():
        if _differs(node.attrs.get(k), v):
            changed[k] = v
    if changed:
        session.run("set_attrs", name, changed)


def _apply_child_width(
    session: Any,
    child_name: str,
    target_w: float,
    stretch_images: bool,
    only_if_wider: bool,
    measurer: Measurer | None,
    _visited: set[str],
) -> None:
    node = session.scene.get_node(child_name)
    if bool(node.attrs.get("locked", False)):
        return
    _, pr = _child_parent_rect(session, child_name, measurer)
    cur_pw = pr[2]
    if only_if_wider and cur_pw <= target_w + 0.5:
        return

    scale = list(node.attrs.get("scale", [1.0, 1.0]))
    sx = abs(float(scale[0])) if len(scale) >= 1 and abs(float(scale[0])) > 1e-4 else 1.0
    sign_x = -1.0 if len(scale) >= 1 and float(scale[0]) < 0 else 1.0
    sign_y = -1.0 if len(scale) >= 2 and float(scale[1]) < 0 else 1.0

    ntype = node.node_type
    if ntype in ("annotation_markdown", "annotation_code"):
        local_w = max(120.0, target_w / sx)
        _set_node_attrs(session, child_name, {"width": round(local_w, 2)})
    elif ntype == "annotation_text":
        local_w = max(80.0, target_w / sx)
        _set_node_attrs(session, child_name, {"text_width": round(local_w, 2)})
    elif ntype == STACK:
        local_w = max(MIN_WIDTH, target_w / sx)
        _set_node_attrs(session, child_name, {"width": round(local_w, 2)})
        reflow_stack(session, child_name, measurer=measurer, target_width=local_w, _visited=_visited)
    elif ntype == "image":
        if not stretch_images and cur_pw <= target_w + 0.5:
            return
        lb = _measure_node(session, child_name, measurer)
        nat_w = max(1.0, lb[2])
        new_s = max(0.02, target_w / nat_w)
        _set_node_attrs(
            session,
            child_name,
            {"scale": [round(sign_x * new_s, 6), round(sign_y * new_s, 6)]},
        )
    elif ntype == "annotation_rect":
        if not stretch_images and cur_pw <= target_w + 0.5:
            return
        lb = _measure_node(session, child_name, measurer)
        nat_w = max(1.0, lb[2])
        local_w = max(16.0, target_w / sx)
        ratio = local_w / nat_w
        new_h = max(16.0, lb[3] * ratio)
        _set_node_attrs(session, child_name, {"size": [round(local_w, 2), round(new_h, 2)]})


def _position_child(
    session: Any,
    child_name: str,
    target_x: float,
    target_y: float,
    measurer: Measurer | None,
) -> tuple[float, float]:
    """Translate ``child_name`` so its parent-space top-left lands at ``(target_x, target_y)``.

    Returns parent-space ``(width, height)``.
    """
    node = session.scene.get_node(child_name)
    _, pr = _child_parent_rect(session, child_name, measurer)
    if not bool(node.attrs.get("locked", False)):
        dx = target_x - pr[0]
        dy = target_y - pr[1]
        if abs(dx) > 0.05 or abs(dy) > 0.05:
            tr = list(node.attrs.get("translate", [0.0, 0.0]))
            nx = round(float(tr[0]) + dx, 2)
            ny = round(float(tr[1]) + dy, 2)
            _set_node_attrs(session, child_name, {"translate": [nx, ny]})
    return pr[2], pr[3]


def _reflow_vertical(
    session: Any,
    stack_name: str,
    attrs: dict[str, Any],
    children: list[str],
    measurer: Measurer | None,
    target_width: float | None,
    _visited: set[str],
) -> None:
    stack_w = max(MIN_WIDTH, float(target_width if target_width is not None else attrs.get("width", DEFAULT_WIDTH)))
    pad_l, pad_t, pad_r, pad_b = chrome_insets(attrs)
    inner_w = max(80.0, stack_w - pad_l - pad_r)
    gap = max(0.0, float(attrs.get("gap", DEFAULT_GAP)))
    fit = str(attrs.get("fit_children", "width"))
    if fit not in FIT_MODES:
        fit = "width"
    align = str(attrs.get("align", "stretch"))
    if align not in ALIGNS:
        align = "stretch"

    if not children:
        total_h = max(EMPTY_STACK_H, pad_t + 36.0 + pad_b)
        _set_node_attrs(session, stack_name, {
            "width": round(stack_w, 2),
            "computed_size": [round(stack_w, 2), round(total_h, 2)],
        })
        return

    cur_y = pad_t
    stretch_images = (fit == "width" and align == "stretch")
    only_if_wider = (fit == "shrink")

    for idx, child_name in enumerate(children):
        if fit in ("width", "shrink"):
            _apply_child_width(
                session,
                child_name,
                inner_w,
                stretch_images=stretch_images,
                only_if_wider=only_if_wider,
                measurer=measurer,
                _visited=_visited,
            )
        elif session.scene.get_node(child_name).node_type == STACK:
            reflow_stack(session, child_name, measurer=measurer, _visited=_visited)

        _, pr = _child_parent_rect(session, child_name, measurer)
        pw, ph = pr[2], pr[3]
        if align == "center":
            tx = pad_l + max(0.0, (inner_w - pw) * 0.5)
        elif align == "end":
            tx = pad_l + max(0.0, inner_w - pw)
        else:
            tx = pad_l

        _, ph = _position_child(session, child_name, tx, cur_y, measurer)
        cur_y += ph + (gap if idx < len(children) - 1 else 0.0)

    total_h = max(32.0, cur_y + pad_b)
    _set_node_attrs(session, stack_name, {
        "width": round(stack_w, 2),
        "computed_size": [round(stack_w, 2), round(total_h, 2)],
    })


def _reflow_horizontal(
    session: Any,
    stack_name: str,
    attrs: dict[str, Any],
    children: list[str],
    measurer: Measurer | None,
    target_width: float | None,
    _visited: set[str],
) -> None:
    pad_l, pad_t, pad_r, pad_b = chrome_insets(attrs)
    gap = max(0.0, float(attrs.get("gap", DEFAULT_GAP)))
    fit = str(attrs.get("fit_children", "height"))
    if fit not in FIT_MODES:
        fit = "height"
    align = str(attrs.get("align", "start"))
    if align not in ALIGNS:
        align = "start"
    row_h = max(MIN_ROW_HEIGHT, float(attrs.get("row_height", DEFAULT_ROW_HEIGHT)))

    fixed_w = target_width if target_width is not None else (
        float(attrs.get("width", DEFAULT_WIDTH)) if fit == "width" else None
    )

    if not children:
        w = max(MIN_WIDTH, float(fixed_w if fixed_w is not None else attrs.get("width", DEFAULT_WIDTH)))
        h = max(row_h if fit == "height" else EMPTY_STACK_H, pad_t + 36.0 + pad_b)
        _set_node_attrs(session, stack_name, {
            "width": round(w, 2),
            "computed_size": [round(w, 2), round(h, 2)],
        })
        return

    if fixed_w is not None:
        stack_w = max(MIN_WIDTH, float(fixed_w))
        inner_w = max(80.0, stack_w - pad_l - pad_r)
        avail_items_w = max(40.0 * len(children), inner_w - gap * max(0, len(children) - 1))

        all_images = all(
            session.scene.get_node(c).node_type == "image" and not bool(session.scene.get_node(c).attrs.get("locked", False))
            for c in children
        )
        if all_images:
            aspects: list[tuple[str, list[float], float]] = []
            sum_aspect = 0.0
            for c in children:
                lb = _measure_node(session, c, measurer)
                asp = max(1.0, lb[2]) / max(1.0, lb[3])
                aspects.append((c, lb, asp))
                sum_aspect += asp
            target_h = avail_items_w / max(1e-4, sum_aspect)
            for c, lb, _asp in aspects:
                node = session.scene.get_node(c)
                scale = list(node.attrs.get("scale", [1.0, 1.0]))
                sx_sign = -1.0 if float(scale[0]) < 0 else 1.0
                sy_sign = -1.0 if float(scale[1]) < 0 else 1.0
                s = max(0.02, target_h / max(1.0, lb[3]))
                _set_node_attrs(session, c, {"scale": [round(sx_sign * s, 6), round(sy_sign * s, 6)]})
        else:
            slot_w = max(60.0, avail_items_w / len(children))
            for c in children:
                _apply_child_width(
                    session,
                    c,
                    slot_w,
                    stretch_images=True,
                    only_if_wider=False,
                    measurer=measurer,
                    _visited=_visited,
                )

        rects: list[tuple[str, float, float]] = []
        max_h = 0.0
        for c in children:
            _, pr = _child_parent_rect(session, c, measurer)
            rects.append((c, pr[2], pr[3]))
            max_h = max(max_h, pr[3])

        cur_x = pad_l
        for idx, (c, pw, ph) in enumerate(rects):
            if align == "center":
                ty = pad_t + max(0.0, (max_h - ph) * 0.5)
            elif align == "end":
                ty = pad_t + max(0.0, max_h - ph)
            else:
                ty = pad_t
            _position_child(session, c, cur_x, ty, measurer)
            cur_x += pw + (gap if idx < len(rects) - 1 else 0.0)

        total_h = max(32.0, pad_t + max_h + pad_b)
        _set_node_attrs(session, stack_name, {
            "width": round(stack_w, 2),
            "computed_size": [round(stack_w, 2), round(total_h, 2)],
        })
        return

    # Natural horizontal strip (fit == "height" / "shrink" / "none")
    for c in children:
        node = session.scene.get_node(c)
        if node.node_type == STACK:
            reflow_stack(session, c, measurer=measurer, _visited=_visited)
        elif node.node_type == "image" and not bool(node.attrs.get("locked", False)):
            if fit == "height":
                lb = _measure_node(session, c, measurer)
                scale = list(node.attrs.get("scale", [1.0, 1.0]))
                sx_sign = -1.0 if float(scale[0]) < 0 else 1.0
                sy_sign = -1.0 if float(scale[1]) < 0 else 1.0
                s = max(0.02, row_h / max(1.0, lb[3]))
                _set_node_attrs(session, c, {"scale": [round(sx_sign * s, 6), round(sy_sign * s, 6)]})
            elif fit == "shrink":
                _, pr = _child_parent_rect(session, c, measurer)
                if pr[3] > row_h + 0.5:
                    lb = _measure_node(session, c, measurer)
                    scale = list(node.attrs.get("scale", [1.0, 1.0]))
                    sx_sign = -1.0 if float(scale[0]) < 0 else 1.0
                    sy_sign = -1.0 if float(scale[1]) < 0 else 1.0
                    s = max(0.02, row_h / max(1.0, lb[3]))
                    _set_node_attrs(session, c, {"scale": [round(sx_sign * s, 6), round(sy_sign * s, 6)]})

    rects = []
    max_h = 0.0
    for c in children:
        _, pr = _child_parent_rect(session, c, measurer)
        rects.append((c, pr[2], pr[3]))
        max_h = max(max_h, pr[3])

    cur_x = pad_l
    for idx, (c, pw, ph) in enumerate(rects):
        if align == "center":
            ty = pad_t + max(0.0, (max_h - ph) * 0.5)
        elif align == "end":
            ty = pad_t + max(0.0, max_h - ph)
        else:
            ty = pad_t
        _position_child(session, c, cur_x, ty, measurer)
        cur_x += pw + (gap if idx < len(rects) - 1 else 0.0)

    total_w = max(MIN_WIDTH, cur_x + pad_r)
    total_h = max(32.0, pad_t + max_h + pad_b)
    _set_node_attrs(session, stack_name, {
        "computed_size": [round(total_w, 2), round(total_h, 2)],
    })


def reflow_stack(
    session: Any,
    stack_name: str,
    measurer: Measurer | None = None,
    target_width: float | None = None,
    _visited: set[str] | None = None,
) -> None:
    """Layout children of ``stack_name`` inside stack local space and update ``computed_size``."""
    scene = session.scene
    if not scene.has(stack_name):
        return
    node = scene.get_node(stack_name)
    if node.node_type != STACK:
        return

    visited = _visited if _visited is not None else set()
    if stack_name in visited:
        return
    visited.add(stack_name)

    attrs = node.attrs
    if bool(attrs.get("collapsed", False)):
        pw, ph = pill_layout(attrs)
        _set_node_attrs(session, stack_name, {"computed_size": [round(pw, 2), round(ph, 2)]})
        return

    children = stack_children(scene, stack_name)
    direction = str(attrs.get("direction", "vertical"))
    if direction == "horizontal":
        _reflow_horizontal(session, stack_name, attrs, children, measurer, target_width, visited)
    else:
        _reflow_vertical(session, stack_name, attrs, children, measurer, target_width, visited)
