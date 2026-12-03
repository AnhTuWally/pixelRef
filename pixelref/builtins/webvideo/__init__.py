"""Online videos: the ``webvideo`` node type, for a YouTube or Vimeo link on the board.

The node stores the link and what was learned about it when it was added: the
provider and video id, a start time, the title, and a poster image (an embedded
asset, so the board shows something useful offline and in exports). Playing it
uses the site's own embedded player in a web view (see ``items.py``). Nothing
is downloaded but the poster, so a video never breaks when the site changes how
it serves streams, and there are no terms-of-service questions about copies.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

from pixelref.plugin_api import CAP_CONTENT, Attr, CommandError, NodeType, SceneError

LONG_SIDE = 480.0
WIDE = 16.0 / 9.0
TALL = 9.0 / 16.0
PROVIDERS = ("youtube", "vimeo")


def check_bookmarks(value: Any) -> list[float]:
    """Bookmarks: times in seconds, sorted, without duplicates (to the hundredth)."""
    if not isinstance(value, (list, tuple)):
        raise SceneError(f"Attribute 'bookmarks' expects a list of times in seconds, got {value!r}")
    times: set[float] = set()
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or item < 0:
            raise SceneError(f"A bookmark is a time in seconds (0 or more), got {item!r}")
        times.add(round(float(item), 2))
    return sorted(times)


def format_time(seconds: float, fraction: bool = False) -> str:
    """``1:05`` / ``1:02:05`` (``1:05.4`` with ``fraction``)."""
    seconds = max(0.0, float(seconds))
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    text = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
    if fraction:
        text += f".{int((seconds - whole) * 10 + 1e-6):d}"  # 83.4 is 83.39999…: still .4
    return text


WEBVIDEO_TYPE = NodeType(
    name="webvideo",
    inherits="canvas_node",
    label="Online Video",
    capabilities=frozenset({CAP_CONTENT}),
    attrs=(
        Attr("url", "string", "", group="Online Video", doc="The link the video was added from"),
        Attr("provider", "enum", "youtube", choices=PROVIDERS, group="Online Video", doc="Site that hosts the video"),
        Attr("video_id", "string", "", group="Online Video", doc="The video's id on that site"),
        Attr("start", "int", 0, minimum=0, group="Online Video", unit="s", doc="Start playing at this time (seconds)"),
        Attr("bookmarks", "any", [], group="Online Video", validator=check_bookmarks, omit_default=True,
             doc="Times worth coming back to (seconds), shown on the player's timeline"),
        Attr("title", "string", "", group="Online Video", doc="The video's title"),
        Attr("aspect", "float", WIDE, minimum=0.1, maximum=10.0, group="Online Video",
             doc="Width / height of the player (16:9 for most videos, 9:16 for Shorts)"),
        Attr("embeddable", "bool", True, group="Online Video",
             doc="False when the owner turned off playback on other sites: it then opens in the browser"),
        Attr("poster", "asset", "", group="Online Video", doc="Embedded poster image (scene file 'assets')"),
    ),
)


_YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_YOUTUBE_HOSTS = ("youtube.com", "youtube-nocookie.com")
_YOUTUBE_PATHS = ("shorts", "embed", "live", "v", "e")


@dataclass(frozen=True)
class VideoRef:
    """What a link points at: ``provider`` and ``video_id`` (a Vimeo id may be ``123/hash`` for an
    unlisted video), where to start, and whether it is a vertical Short."""

    provider: str
    video_id: str
    start: int = 0
    vertical: bool = False

    @property
    def aspect(self) -> float:
        return TALL if self.vertical else WIDE


def parse_time(value: str) -> int:
    """Seconds from ``90``, ``90s``, ``1m30s``, ``1h2m3s`` or ``01:30`` (0 when it isn't a time)."""
    value = (value or "").strip().lower()
    if not value:
        return 0
    if re.fullmatch(r"\d+", value):
        return int(value)
    if re.fullmatch(r"\d+(:\d{1,2}){1,2}", value):
        total = 0
        for part in value.split(":"):
            total = total * 60 + int(part)
        return total
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", value)
    if not match or not any(match.groups()):
        return 0
    hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _host(netloc: str) -> str:
    host = netloc.lower().rsplit("@", 1)[-1].split(":", 1)[0]
    for prefix in ("www.", "m.", "music."):
        if host.startswith(prefix):
            return host[len(prefix):]
    return host


def parse_video_url(url: str) -> VideoRef | None:
    """The video a YouTube or Vimeo link points at, or None for any other link."""
    text = (url or "").strip()
    if not re.match(r"https?://", text, flags=re.IGNORECASE):
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = _host(parts.netloc)
    query = parse_qs(parts.query)
    fragment = parse_qs(parts.fragment)
    segments = [s for s in parts.path.split("/") if s]

    def first(name: str) -> str:
        for source in (query, fragment):
            if source.get(name):
                return source[name][0]
        return ""

    start = parse_time(first("t") or first("start") or first("time_continue"))
    if host in _YOUTUBE_HOSTS:
        video_id, vertical = "", False
        if segments[:1] == ["watch"]:
            video_id = first("v")
        elif len(segments) >= 2 and segments[0] in _YOUTUBE_PATHS:
            video_id, vertical = segments[1], segments[0] == "shorts"
        if _YOUTUBE_ID.fullmatch(video_id or ""):
            return VideoRef("youtube", video_id, start, vertical)
        return None
    if host == "youtu.be":
        if segments and _YOUTUBE_ID.fullmatch(segments[0]):
            return VideoRef("youtube", segments[0], start)
        return None
    if host in ("vimeo.com", "player.vimeo.com"):
        numbers = [i for i, s in enumerate(segments) if s.isdigit()]
        if not numbers:
            return None
        index = numbers[0]
        if host == "player.vimeo.com" and segments[:1] != ["video"]:
            return None
        video_id = segments[index]
        # An unlisted video's link carries a hash after the id (vimeo.com/123/abc or ?h=abc).
        secret = first("h") or (segments[index + 1] if len(segments) > index + 1 else "")
        if secret and re.fullmatch(r"[0-9a-f]{6,}", secret):
            video_id = f"{video_id}/{secret}"
        return VideoRef("vimeo", video_id, start)
    return None


def watch_url(provider: str, video_id: str, start: int = 0) -> str:
    """The video's page on its site (for "Open in Browser")."""
    if provider == "vimeo":
        base = f"https://vimeo.com/{video_id}"
        return f"{base}#t={int(start)}s" if start else base
    base = f"https://www.youtube.com/watch?v={video_id}"
    return f"{base}&t={int(start)}s" if start else base


def embed_url(provider: str, video_id: str, start: int = 0, autoplay: bool = True) -> str:
    """The site's embedded player for the video (what plays on the board)."""
    if provider == "vimeo":
        number, _, secret = video_id.partition("/")
        params = [f"h={secret}"] if secret else []
        params += ["autoplay=1"] if autoplay else []
        url = f"https://player.vimeo.com/video/{number}" + (f"?{'&'.join(params)}" if params else "")
        return f"{url}#t={int(start)}s" if start else url
    params = ["rel=0", "playsinline=1"] + (["autoplay=1"] if autoplay else []) + ([f"start={int(start)}"] if start else [])
    return f"https://www.youtube-nocookie.com/embed/{video_id}?{'&'.join(params)}"


def oembed_url(provider: str, video_id: str) -> str:
    """Where the site answers with the video's title and poster (JSON; no account or key needed)."""
    from urllib.parse import quote

    page = quote(watch_url(provider, video_id), safe="")
    if provider == "vimeo":
        return f"https://vimeo.com/api/oembed.json?url={page}"
    return f"https://www.youtube.com/oembed?format=json&url={page}"


def fallback_poster_url(provider: str, video_id: str) -> str:
    """A poster to try when the oEmbed answer has none (YouTube's thumbnails need no lookup)."""
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" if provider == "youtube" else ""


def node_size(aspect: float) -> tuple[float, float]:
    """The node's size before scaling: 480 px along its long side, at the player's aspect."""
    aspect = max(0.1, float(aspect or WIDE))
    return (LONG_SIDE, LONG_SIDE / aspect) if aspect >= 1.0 else (LONG_SIDE * aspect, LONG_SIDE)


class WebVideoApi:
    """Creating online video nodes (shared by the headless command and the UI)."""

    def __init__(self, ctx: Any) -> None:
        self.session = ctx.session

    def create(self, url: str, x: float, y: float, title: str = "", poster: bytes = b"",
               embeddable: bool = True, centered: bool = True, aspect: float | None = None) -> str:
        ref = parse_video_url(url)
        if ref is None:
            raise CommandError(f"Not a YouTube or Vimeo link: {url}")
        scene = self.session.scene
        ratio = float(aspect) if aspect else ref.aspect
        width, height = node_size(ratio)
        if centered:
            x -= width / 2.0
            y -= height / 2.0
        name = scene.unique_name(_name_hint(title) or ("YouTube" if ref.provider == "youtube" else "Vimeo"))
        attrs: dict[str, Any] = {
            "url": url.strip(), "provider": ref.provider, "video_id": ref.video_id, "start": ref.start,
            "title": title, "aspect": round(ratio, 6), "embeddable": bool(embeddable),
            "poster": scene.add_asset(poster, name=f"{name}.jpg") if poster else "",
            "translate": [round(x, 3), round(y, 3)], "scale": [1.0, 1.0], "rotate": 0.0,
        }
        scene.create_node("webvideo", name, attrs=attrs)
        scene.emit("media.added", {"name": name})
        return name


def _name_hint(title: str) -> str:
    """A short node name from a video title."""
    words = re.sub(r"[^\w\s-]", " ", title or "").split()
    return " ".join(words)[:40].strip()


def activate(ctx: Any) -> None:
    session = ctx.session

    def local_bounds(_sess: Any, node: Any) -> list[float] | None:
        width, height = node_size(node.attrs.get("aspect", WIDE))
        return [0.0, 0.0, width, height]

    WEBVIDEO_TYPE.compute = {"local_bounds": local_bounds}
    ctx.register_node_type(WEBVIDEO_TYPE)
    api = WebVideoApi(ctx)
    ctx.provide_service("webvideos", api)

    def add_url(url: str, translate: Any = None, title: str = "") -> str:
        """Add a YouTube or Vimeo link as an online video node. Returns the node name.

        Headless, the node has no title or poster: the app looks those up when a link is pasted,
        dropped or added with *Add Online Video…*."""
        x, y = (float(translate[0]), float(translate[1])) if translate is not None else (0.0, 0.0)
        name = api.create(url, x, y, title=title)
        session.selection.set([name])
        return name

    ctx.command("add_url", add_url, label="Add online video")


def activate_ui(ui: Any) -> None:
    from .ui import activate_webvideo_ui

    activate_webvideo_ui(ui)
