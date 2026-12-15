"""Style profiles: which attributes of a node type the style randomizer may vary.

Plugins contribute a :class:`StyleProfile` to the ``style.profiles`` extension point
(``ctx.contribute("style.profiles", StyleProfile(...))``); the ``style_vary`` plugin reads
them. Contributing needs nothing loaded: a contribution made before the point is declared
waits for it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

POINT = "style.profiles"


@dataclass
class StyleProfile:
    """How to give items of ``node_type`` distinct, readable styles.

    * ``colors``: colour attributes to vary; the first is the primary colour, the one kept
      apart from other items and readable on the canvas background.
    * ``text_pairs``: ``(text_attr, fill_attr)``: the text colour is set to black or white,
      whichever reads on the fill (at least 4.5:1).
    * ``borders``: ``(border_color_attr, border_width_attr, fill_attr)``: a fill too close to
      the canvas background gets a contrasting border.
    * ``choices``: ``{attr: values}`` always varied (e.g. a marker's shape); also used to keep
      styles apart when their colours are close (or close for colour-blind viewers).
    * ``optional_choices``: like ``choices``, varied only when asked (e.g. label style).
    * ``vary``: ``vary(session, names, optional, rng) -> list[str]`` takes over "Vary Style"
      for this type (steps re-rolls whole number sets with it).
    * ``min_contrast``: what the primary colour needs against the canvas background.
    """

    node_type: str
    colors: tuple[str, ...] = ()
    text_pairs: tuple[tuple[str, str], ...] = ()
    borders: tuple[tuple[str, str, str], ...] = ()
    choices: dict[str, tuple] = field(default_factory=dict)
    optional_choices: dict[str, tuple] = field(default_factory=dict)
    vary: Callable[..., Any] | None = None
    min_contrast: float = 3.0

    def attrs(self, optional: bool = False) -> list[str]:
        """Every attribute this profile writes."""
        names = list(self.colors)
        names += [text for text, _fill in self.text_pairs]
        for color, width, _fill in self.borders:
            names += [color, width]
        names += list(self.choices)
        if optional:
            names += list(self.optional_choices)
        return list(dict.fromkeys(names))
