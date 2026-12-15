"""Pure-Python Markdown parser (Obsidian-flavored subset, no Qt dependency).

Produces a lightweight block/inline AST with exact 0-based line indices into the
source text so interactive task checkboxes can toggle directly on any line
(including after YAML frontmatter or inside callouts/blockquotes).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class InlineSpan:
    kind: str  # "text", "code", "link", "wikilink", "image", "tag", "break"
    text: str
    href: str = ""
    bold: bool = False
    italic: bool = False
    strike: bool = False
    highlight: bool = False
    code: bool = False


@dataclass
class Heading:
    level: int
    spans: list[InlineSpan]
    plain: str
    line: int


@dataclass
class Paragraph:
    spans: list[InlineSpan]
    line: int


@dataclass
class ListItem:
    spans: list[InlineSpan]
    indent: int
    ordered: bool
    number: int
    task: bool | None  # None = normal list item, False = unchecked, True = checked
    line: int


@dataclass
class ListBlock:
    items: list[ListItem]


@dataclass
class CodeBlock:
    language: str
    code: str
    line: int


@dataclass
class Blockquote:
    blocks: list[Any]
    line: int


@dataclass
class Callout:
    kind: str
    title: str
    blocks: list[Any]
    line: int


@dataclass
class Table:
    headers: list[list[InlineSpan]]
    alignments: list[str]  # "left", "center", "right"
    rows: list[list[list[InlineSpan]]]
    line: int


@dataclass
class Rule:
    line: int


@dataclass
class ParsedDocument:
    frontmatter: dict[str, Any] = field(default_factory=dict)
    blocks: list[Any] = field(default_factory=list)
    outline: list[tuple[int, str, int]] = field(default_factory=list)
    title: str = ""
    task_count: int = 0
    tasks_done: int = 0


_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})(?:\s+(.*?))?\s*$")
_RULE_RE = re.compile(r"^\s{0,3}(?:([-*_])\s*){3,}$")
_QUOTE_RE = re.compile(r"^\s{0,3}>(.*)$")
_CALLOUT_RE = re.compile(r"^\s*\[!([A-Za-z0-9_-]+)\]([+-])?(?:\s+(.*))?$")
_LIST_RE = re.compile(r"^([ \t]*)(?:([-*+])|(\d+)([.)]))(?:\s+(.*)|$)")
_TASK_RE = re.compile(r"^\[([ xX])\](?:\s+(.*)|$)$")
_TASK_TOGGLE_RE = re.compile(r"^(\s*(?:>\s*)*(?:[-*+]|\d+[.)])\s+\[)([ xX])(\](?:\s.*|$))$")
_TABLE_DELIM_RE = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(?:\|\s*:?-{1,}:?\s*)*\|?\s*$")
_URL_RE = re.compile(r"https?://[^\s<>()]+(?:\([^\s<>()]*\)[^\s<>()]*)*")
_TAG_RE = re.compile(r"#([A-Za-z][A-Za-z0-9_/-]*)")
_FM_KV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*)\s*:\s*(.*)$")
_INT_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+$")
_TRAILING_PUNCT = ".,;:!?)]}'\""


def normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def content_hash(text: str) -> str:
    """Stable SHA-256 hex digest of normalized Markdown text."""
    return hashlib.sha256(normalize_newlines(text).encode("utf-8")).hexdigest()


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        if len(val) >= 2:
            return val[1:-1]
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "~"):
        return None
    if _INT_RE.match(val):
        try:
            return int(val)
        except ValueError:
            return val
    if _FLOAT_RE.match(val):
        try:
            return float(val)
        except ValueError:
            return val
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(part) for part in inner.split(",") if part.strip()]
    return val


def parse_frontmatter(text: str) -> tuple[dict[str, Any], list[str], int]:
    """Parse optional leading YAML frontmatter.

    Returns ``(metadata_dict, body_lines, line_offset)``. Never raises on
    malformed frontmatter (falls back to treating the whole text as body).
    """
    normalized = normalize_newlines(text)
    if normalized.startswith("\ufeff"):
        normalized = normalized[1:]
    lines = normalized.split("\n")
    if not lines or lines[0].rstrip() != "---":
        return {}, lines, 0
    close_idx = None
    for idx in range(1, len(lines)):
        stripped = lines[idx].rstrip()
        if stripped in ("---", "..."):
            close_idx = idx
            break
    if close_idx is None:
        return {}, lines, 0

    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for raw in lines[1:close_idx]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            existing = meta.get(current_list_key)
            if not isinstance(existing, list):
                existing = []
                meta[current_list_key] = existing
            existing.append(_parse_yaml_scalar(stripped[2:]))
            continue
        match = _FM_KV_RE.match(stripped)
        if not match:
            current_list_key = None
            continue
        key, rest = match.group(1).strip(), match.group(2).strip()
        if not rest:
            meta[key] = []
            current_list_key = key
        else:
            meta[key] = _parse_yaml_scalar(rest)
            current_list_key = None
    return meta, lines[close_idx + 1:], close_idx + 1


def plain_of_spans(spans: list[InlineSpan]) -> str:
    return "".join(s.text for s in spans)


def _merge_span(out: list[InlineSpan], span: InlineSpan) -> None:
    if not span.text and span.kind != "break":
        return
    if (
        out
        and span.kind == "text"
        and out[-1].kind == "text"
        and out[-1].bold == span.bold
        and out[-1].italic == span.italic
        and out[-1].strike == span.strike
        and out[-1].highlight == span.highlight
        and out[-1].code == span.code
        and out[-1].href == span.href
    ):
        prev = out[-1]
        out[-1] = InlineSpan(
            kind="text",
            text=prev.text + span.text,
            href=prev.href,
            bold=prev.bold,
            italic=prev.italic,
            strike=prev.strike,
            highlight=prev.highlight,
            code=prev.code,
        )
        return
    out.append(span)


def _find_matching_paren(text: str, start: int) -> int:
    """Given ``text[start] == '('``, return index of matching ``')'`` or -1."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _find_closing_bracket(text: str, start: int) -> int:
    """Given ``text[start] == '['``, return matching ``']'`` or -1."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            end_bt = text.find("`", i + 1)
            if end_bt > 0:
                i = end_bt + 1
                continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def parse_inline(
    text: str,
    *,
    bold: bool = False,
    italic: bool = False,
    strike: bool = False,
    highlight: bool = False,
    href: str = "",
    link_kind: str = "",
) -> list[InlineSpan]:
    """Parse Markdown inline spans with optional inherited formatting."""
    out: list[InlineSpan] = []
    i = 0
    n = len(text)

    def emit_plain(chunk: str) -> None:
        if not chunk:
            return
        _merge_span(
            out,
            InlineSpan(
                kind=link_kind or "text",
                text=chunk,
                href=href,
                bold=bold,
                italic=italic,
                strike=strike,
                highlight=highlight,
                code=False,
            ),
        )

    while i < n:
        ch = text[i]

        # Backslash escape
        if ch == "\\" and i + 1 < n and not text[i + 1].isalnum():
            emit_plain(text[i + 1])
            i += 2
            continue

        # Inline code span
        if ch == "`":
            tick_end = i
            while tick_end < n and text[tick_end] == "`":
                tick_end += 1
            ticks = text[i:tick_end]
            close = text.find(ticks, tick_end)
            while close != -1:
                after_close = close + len(ticks)
                if after_close >= n or text[after_close] != "`":
                    break
                close = text.find(ticks, after_close)
            if close != -1:
                inner = text[tick_end:close]
                if len(inner) >= 2 and inner.startswith(" ") and inner.endswith(" ") and inner.strip():
                    inner = inner[1:-1]
                _merge_span(
                    out,
                    InlineSpan(
                        kind=link_kind or "code",
                        text=inner,
                        href=href,
                        bold=bold,
                        italic=italic,
                        strike=strike,
                        highlight=highlight,
                        code=True,
                    ),
                )
                i = close + len(ticks)
                continue
            emit_plain(ticks)
            i = tick_end
            continue

        # Image ![alt](src)
        if ch == "!" and i + 1 < n and text[i + 1] == "[":
            close_br = _find_closing_bracket(text, i + 1)
            if close_br != -1 and close_br + 1 < n and text[close_br + 1] == "(":
                close_par = _find_matching_paren(text, close_br + 1)
                if close_par != -1:
                    alt = text[i + 2 : close_br]
                    raw_target = text[close_br + 2 : close_par].strip()
                    src = raw_target.split(None, 1)[0].strip("<>") if raw_target else ""
                    _merge_span(
                        out,
                        InlineSpan(
                            kind="image",
                            text=alt or src,
                            href=src,
                            bold=bold,
                            italic=italic,
                            strike=strike,
                            highlight=highlight,
                        ),
                    )
                    i = close_par + 1
                    continue

        # Wikilink [[target]] or [[target|alias]]
        if ch == "[" and text.startswith("[[", i) and not href:
            close_wl = text.find("]]", i + 2)
            if close_wl != -1 and "\n" not in text[i + 2 : close_wl]:
                inside = text[i + 2 : close_wl].strip()
                if inside:
                    if "|" in inside:
                        target, alias = inside.split("|", 1)
                        target, label = target.strip(), alias.strip() or target.strip()
                    else:
                        target = label = inside
                    _merge_span(
                        out,
                        InlineSpan(
                            kind="wikilink",
                            text=label,
                            href=f"wikilink:{target}",
                            bold=bold,
                            italic=italic,
                            strike=strike,
                            highlight=highlight,
                        ),
                    )
                    i = close_wl + 2
                    continue

        # Markdown link [label](url)
        if ch == "[" and not href:
            close_br = _find_closing_bracket(text, i)
            if close_br != -1 and close_br + 1 < n and text[close_br + 1] == "(":
                close_par = _find_matching_paren(text, close_br + 1)
                if close_par != -1:
                    label = text[i + 1 : close_br]
                    raw_target = text[close_br + 2 : close_par].strip()
                    url = ""
                    if raw_target.startswith("<") and ">" in raw_target:
                        url = raw_target[1 : raw_target.index(">")].strip()
                    elif raw_target:
                        url = raw_target.split(None, 1)[0]
                    children = parse_inline(
                        label,
                        bold=bold,
                        italic=italic,
                        strike=strike,
                        highlight=highlight,
                        href=url,
                        link_kind="link",
                    )
                    if not children:
                        children = [
                            InlineSpan(
                                kind="link", text=url, href=url, bold=bold, italic=italic, strike=strike, highlight=highlight
                            )
                        ]
                    for sp in children:
                        _merge_span(out, sp)
                    i = close_par + 1
                    continue

        # Delimiters: ** __ ~~ == * _
        matched_delim = False
        for delim, kw in (("**", "bold"), ("__", "bold"), ("~~", "strike"), ("==", "highlight")):
            if text.startswith(delim, i):
                if delim == "__" and i > 0 and text[i - 1].isalnum():
                    break
                close = text.find(delim, i + len(delim))
                while close != -1 and delim == "__" and close + 2 < n and text[close + 2].isalnum():
                    close = text.find(delim, close + 2)
                if close != -1 and close > i + len(delim):
                    inner = text[i + len(delim) : close]
                    if not inner.startswith(" ") and not inner.endswith(" "):
                        sub = parse_inline(
                            inner,
                            bold=bold or (kw == "bold"),
                            italic=italic,
                            strike=strike or (kw == "strike"),
                            highlight=highlight or (kw == "highlight"),
                            href=href,
                            link_kind=link_kind,
                        )
                        for sp in sub:
                            _merge_span(out, sp)
                        i = close + len(delim)
                        matched_delim = True
                        break
        if matched_delim:
            continue

        if ch in ("*", "_"):
            # Avoid matching inside snake_case_identifiers
            if ch == "_" and i > 0 and text[i - 1].isalnum():
                emit_plain(ch)
                i += 1
                continue
            close = text.find(ch, i + 1)
            while close != -1:
                if ch == "_" and close + 1 < n and text[close + 1].isalnum():
                    close = text.find(ch, close + 1)
                    continue
                if text[close - 1] == "\\":
                    close = text.find(ch, close + 1)
                    continue
                break
            if close != -1 and close > i + 1:
                inner = text[i + 1 : close]
                if not inner.startswith(" ") and not inner.endswith(" "):
                    sub = parse_inline(
                        inner,
                        bold=bold,
                        italic=True,
                        strike=strike,
                        highlight=highlight,
                        href=href,
                        link_kind=link_kind,
                    )
                    for sp in sub:
                        _merge_span(out, sp)
                    i = close + 1
                    continue

        # Bare URL
        if not href and text.startswith(("http://", "https://"), i):
            match = _URL_RE.match(text, i)
            if match:
                url = match.group(0).rstrip(_TRAILING_PUNCT)
                if len(url) > 8:
                    _merge_span(
                        out,
                        InlineSpan(
                            kind="link", text=url, href=url, bold=bold, italic=italic, strike=strike, highlight=highlight
                        ),
                    )
                    i += len(url)
                    continue

        # Inline #tag
        if ch == "#" and not href and (i == 0 or text[i - 1].isspace()):
            match = _TAG_RE.match(text, i)
            if match:
                _merge_span(
                    out,
                    InlineSpan(
                        kind="tag",
                        text=match.group(0),
                        href=f"tag:{match.group(1)}",
                        bold=bold,
                        italic=italic,
                        strike=strike,
                        highlight=highlight,
                    ),
                )
                i = match.end()
                continue

        emit_plain(ch)
        i += 1

    return out


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith("\\|"):
        stripped = stripped[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(stripped):
        if stripped[i] == "\\" and i + 1 < len(stripped) and stripped[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if stripped[i] == "|":
            cells.append("".join(buf).strip())
            buf.clear()
        else:
            buf.append(stripped[i])
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _table_alignments(delim_line: str) -> list[str] | None:
    if "|" not in delim_line or not _TABLE_DELIM_RE.match(delim_line):
        return None
    aligns: list[str] = []
    for cell in _split_table_row(delim_line):
        c = cell.strip()
        if not c or not all(ch in "-:" for ch in c) or "-" not in c:
            return None
        left_c, right_c = c.startswith(":"), c.endswith(":")
        if left_c and right_c:
            aligns.append("center")
        elif right_c:
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _starts_block(lines: list[str], idx: int) -> bool:
    line = lines[idx]
    if not line.strip():
        return True
    if _FENCE_RE.match(line) or _HEADING_RE.match(line) or _RULE_RE.match(line) or _QUOTE_RE.match(line):
        return True
    if _LIST_RE.match(line):
        return True
    if "|" in line and idx + 1 < len(lines) and _table_alignments(lines[idx + 1]) is not None:
        return True
    return False


def _parse_lines(lines: list[str], line_offset: int, outline: list[tuple[int, str, int]], counts: list[int]) -> list[Any]:
    blocks: list[Any] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        line_no = line_offset + i

        # Fenced code block
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            fence = fence_match.group(1)
            lang = fence_match.group(2).strip().split(None, 1)[0].lower() if fence_match.group(2).strip() else "plain"
            fence_char, fence_len = fence[0], len(fence)
            code_lines: list[str] = []
            j = i + 1
            while j < n:
                end_line = lines[j].strip()
                if end_line.startswith(fence_char * fence_len) and set(end_line) == {fence_char}:
                    j += 1
                    break
                code_lines.append(lines[j])
                j += 1
            blocks.append(CodeBlock(language=lang, code="\n".join(code_lines), line=line_no))
            i = j
            continue

        # Horizontal rule (check before list so '---' or '* * *' isn't confused with '- ')
        if _RULE_RE.match(line):
            blocks.append(Rule(line=line_no))
            i += 1
            continue

        # ATX Heading
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            raw_text = re.sub(r"\s+#+\s*$", "", (heading_match.group(2) or "").strip())
            spans = parse_inline(raw_text)
            plain = plain_of_spans(spans)
            blocks.append(Heading(level=level, spans=spans, plain=plain, line=line_no))
            outline.append((level, plain, line_no))
            i += 1
            continue

        # Blockquote / Obsidian Callout
        quote_match = _QUOTE_RE.match(line)
        if quote_match:
            inner_lines: list[str] = []
            j = i
            while j < n:
                qm = _QUOTE_RE.match(lines[j])
                if not qm:
                    break
                inner = qm.group(1)
                inner_lines.append(inner[1:] if inner.startswith(" ") else inner)
                j += 1
            callout_match = _CALLOUT_RE.match(inner_lines[0]) if inner_lines else None
            if callout_match:
                kind = callout_match.group(1).lower()
                title = (callout_match.group(3) or "").strip() or kind.capitalize()
                nested = _parse_lines(inner_lines[1:], line_no + 1, outline, counts)
                blocks.append(Callout(kind=kind, title=title, blocks=nested, line=line_no))
            else:
                nested = _parse_lines(inner_lines, line_no, outline, counts)
                blocks.append(Blockquote(blocks=nested, line=line_no))
            i = j
            continue

        # GFM Table
        if "|" in line and i + 1 < n:
            aligns = _table_alignments(lines[i + 1])
            if aligns is not None:
                raw_headers = _split_table_row(line)
                cols = max(len(raw_headers), len(aligns))
                aligns = aligns + ["left"] * (cols - len(aligns))
                headers = [parse_inline(raw_headers[c] if c < len(raw_headers) else "") for c in range(cols)]
                rows: list[list[list[InlineSpan]]] = []
                j = i + 2
                while j < n and lines[j].strip() and "|" in lines[j] and not _FENCE_RE.match(lines[j]):
                    raw_row = _split_table_row(lines[j])
                    rows.append([parse_inline(raw_row[c] if c < len(raw_row) else "") for c in range(cols)])
                    j += 1
                blocks.append(Table(headers=headers, alignments=aligns[:cols], rows=rows, line=line_no))
                i = j
                continue

        # List (bullet, ordered, task)
        list_match = _LIST_RE.match(line)
        if list_match:
            items: list[ListItem] = []
            j = i
            while j < n:
                cur = lines[j]
                if not cur.strip():
                    if j + 1 < n and _LIST_RE.match(lines[j + 1]):
                        j += 1
                        continue
                    break
                lm = _LIST_RE.match(cur)
                if not lm:
                    break
                indent_str, bullet, num_str, _sep, body = lm.groups()
                indent = len(indent_str.replace("\t", "  ")) // 2
                ordered = num_str is not None
                number = int(num_str) if num_str is not None else 0
                text_body = (body or "").strip()
                task: bool | None = None
                tm = _TASK_RE.match(text_body)
                if tm:
                    task = tm.group(1).lower() == "x"
                    text_body = (tm.group(2) or "").strip()
                    counts[0] += 1
                    if task:
                        counts[1] += 1
                items.append(
                    ListItem(
                        spans=parse_inline(text_body),
                        indent=indent,
                        ordered=ordered,
                        number=number,
                        task=task,
                        line=line_offset + j,
                    )
                )
                j += 1
            blocks.append(ListBlock(items=items))
            i = j
            continue

        # Paragraph
        para_spans: list[InlineSpan] = []
        j = i
        while j < n and not _starts_block(lines, j):
            seg = lines[j]
            if seg.endswith("\\"):
                seg = seg[:-1]
            elif seg.endswith("  "):
                seg = seg.rstrip()
            if j > i:
                para_spans.append(InlineSpan(kind="break", text="\n"))
            for sp in parse_inline(seg.strip() if j > i else seg):
                _merge_span(para_spans, sp)
            j += 1
        if not para_spans and j == i:
            # Defensive fallback if a line triggered _starts_block ambiguously
            para_spans = parse_inline(line)
            j = i + 1
        blocks.append(Paragraph(spans=para_spans, line=line_no))
        i = j

    return blocks


def parse_markdown(text: str) -> ParsedDocument:
    """Parse normalized Markdown (with optional YAML frontmatter) into a :class:`ParsedDocument`."""
    frontmatter, body_lines, offset = parse_frontmatter(text)
    outline: list[tuple[int, str, int]] = []
    counts = [0, 0]  # [task_count, tasks_done]
    blocks = _parse_lines(body_lines, offset, outline, counts)
    title = ""
    if isinstance(frontmatter.get("title"), str) and frontmatter["title"].strip():
        title = frontmatter["title"].strip()
    elif outline:
        title = outline[0][1]
    return ParsedDocument(
        frontmatter=frontmatter,
        blocks=blocks,
        outline=outline,
        title=title,
        task_count=counts[0],
        tasks_done=counts[1],
    )


def toggle_task_line(markdown: str, line_index: int) -> tuple[str, bool]:
    """Flip ``[ ]`` <-> ``[x]`` on exact 0-based ``line_index``. Returns ``(new_markdown, checked)``."""
    normalized = normalize_newlines(markdown)
    lines = normalized.split("\n")
    if not 0 <= line_index < len(lines):
        raise ValueError(f"Line {line_index} out of range")
    match = _TASK_TOGGLE_RE.match(lines[line_index])
    if not match:
        raise ValueError(f"Line {line_index} has no Markdown task checkbox")
    checked = match.group(2) == " "
    lines[line_index] = f"{match.group(1)}{'x' if checked else ' '}{match.group(3)}"
    return "\n".join(lines), checked


def derive_title(markdown: str, explicit_title: str = "", fallback: str = "Markdown") -> str:
    """Human title for collapsed pills & stack headers."""
    clean = str(explicit_title or "").strip()
    if clean:
        return clean
    doc = parse_markdown(markdown)
    if doc.title:
        return doc.title[:48]
    for block in doc.blocks:
        if isinstance(block, Paragraph):
            txt = plain_of_spans(block.spans).strip().splitlines()[0] if block.spans else ""
            if txt:
                return (txt[:45] + "…") if len(txt) > 48 else txt
        elif isinstance(block, ListBlock) and block.items:
            txt = plain_of_spans(block.items[0].spans).strip()
            if txt:
                return (txt[:45] + "…") if len(txt) > 48 else txt
        elif isinstance(block, Callout):
            return block.title[:48]
    return fallback
