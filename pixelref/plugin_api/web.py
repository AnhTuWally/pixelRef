"""Web links in drops and pastes, shared by the plugins that take them (images, online videos,
streamed movies)."""

from __future__ import annotations

import re
from typing import Any

from PySide6.QtCore import QUrl


def web_urls(mime: Any) -> list[QUrl]:
    """The http(s) links a drop or paste carries: its URL list, or else its text when the text is
    nothing but one link (what copying a browser's address bar gives)."""
    urls = [u for u in mime.urls() if u.scheme() in ("http", "https")] if mime.hasUrls() else []
    if not urls:
        text = mime.text().strip() if mime.hasText() else ""
        if re.fullmatch(r"https?://\S+", text):
            urls = [QUrl(text)]
    return urls
