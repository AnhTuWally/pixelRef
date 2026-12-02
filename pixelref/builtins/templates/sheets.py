"""Batches: many sheets of one template, from a JSON file, a spreadsheet (CSV / TSV, or rows pasted
from one) or a folder of folders.

A *sheet* is the same data ``templates.fill`` takes ({field: value, "defaults": {...}}), plus an
optional ``"file"``: the name its render is saved under. Everything here is plain data in, plain
data out: no scene, no Qt.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
from pathlib import Path
from typing import Any

from pixelref.core import png_meta

FILE_KEY = "file"
PNG_CHUNK = b"pxIN"  # a template render's inputs (private, dropped by editors that re-encode the pixels)
PNG_VERSION = 1
MAX_PNG_INPUTS = 16 * 1024 * 1024
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".exr"}
LIST_SPLIT = re.compile(r"\s*[;|\n]\s*")
FILE_HEADERS = {"file", "filename", "file name", "output", "sheet", "name of file"}


class SheetError(ValueError):
    """Sheets data that can't be read (the message says where)."""


def plain(name: str) -> str:
    """A name compared loosely: lower case, letters and digits only ("Hero Shot" = "hero_shot")."""
    return re.sub(r"[^0-9a-z]+", "", name.lower())


def sheets_from_data(data: Any) -> list[dict[str, Any]]:
    """A list of sheets, or {"defaults": {...}, "sheets": [...]} (the defaults go under each
    sheet's own), or one sheet on its own."""
    if isinstance(data, list):
        sheets, shared = data, {}
    elif isinstance(data, dict) and "sheets" in data:
        sheets, shared = data["sheets"], data.get("defaults") or {}
        if not isinstance(sheets, list):
            raise SheetError("sheets: expected a list of sheets")
        if not isinstance(shared, dict):
            raise SheetError("defaults: expected an object")
    elif isinstance(data, dict):
        sheets, shared = [data], {}
    else:
        raise SheetError("Expected a list of sheets: [{\"Field\": value, ...}, ...]")
    out = []
    for index, sheet in enumerate(sheets):
        if not isinstance(sheet, dict):
            raise SheetError(f"sheets[{index}]: expected an object, got {type(sheet).__name__}")
        sheet = dict(sheet)
        if shared:
            own = sheet.get("defaults") or {}
            if not isinstance(own, dict):
                raise SheetError(f"sheets[{index}].defaults: expected an object")
            sheet["defaults"] = {**shared, **own}
        out.append(sheet)
    return out


def sheets_from_table(text: str, fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows of a spreadsheet (CSV, or tab-separated as pasted from one). The first row names the
    columns: field names (compared loosely) and optionally a file-name column. Empty cells keep
    the sample; a grid's cell lists its images separated by ``;``, ``|`` or new lines."""
    if not text.strip():
        return []
    first = text.lstrip().splitlines()[0]
    delimiter = "\t" if "\t" in first else (";" if first.count(";") > first.count(",") else ",")
    rows = [row for row in csv.reader(io.StringIO(text.strip("\n")), delimiter=delimiter)
            if any(cell.strip() for cell in row)]
    if not rows:
        return []
    by_plain = {plain(f["name"]): f for f in fields}
    columns: list[tuple[str, str] | None] = []  # (key, kind) per column
    unknown = []
    for header in rows[0]:
        key = plain(header)
        if not key:
            columns.append(None)
        elif key in by_plain:
            columns.append((by_plain[key]["name"], by_plain[key]["kind"]))
        elif header.strip().lower() in FILE_HEADERS:
            columns.append((FILE_KEY, "file"))
        elif "." in header and plain(header.rsplit(".", 1)[1]) in by_plain:
            # "contact_sheet_v.front": that template's own value (which template is checked on filling)
            prefix, name = header.strip().rsplit(".", 1)
            field = by_plain[plain(name)]
            columns.append((f"{prefix.strip()}.{field['name']}", field["kind"]))
        else:
            columns.append(None)
            unknown.append(header.strip())
    if not any(columns):
        names = ", ".join(f["name"] for f in fields) or "none"
        raise SheetError(f"The first row should name the columns: this template's fields are {names}")
    if unknown:
        raise SheetError(f"Column {unknown[0]!r} is not a field (this template has: "
                         f"{', '.join(f['name'] for f in fields)})")
    sheets = []
    for row in rows[1:]:
        sheet: dict[str, Any] = {}
        for column, cell in zip(columns, row):
            cell = cell.strip()
            if column is None or not cell:
                continue
            key, kind = column
            sheet[key] = [part for part in LIST_SPLIT.split(cell) if part] if kind == "grid" else cell
        sheets.append(sheet)
    return sheets


def inputs_chunk(template: str, board: str, inputs: dict[str, Any]) -> bytes:
    """The PNG chunk payload saying what a template render was filled with."""
    return json.dumps({"pixelref_template_inputs": PNG_VERSION, "template": template, "board": board,
                       "inputs": inputs}, ensure_ascii=False).encode("utf-8")


def inputs_from_png(path: str | Path) -> dict[str, Any] | None:
    """What a template render was filled with ({template, board, inputs}), or None for a PNG
    without it. Raises SheetError for a damaged one."""
    try:
        payload = png_meta.read_chunk(path, PNG_CHUNK, MAX_PNG_INPUTS)
    except png_meta.PngError as exc:
        raise SheetError(f"{Path(path).name}: {exc}") from exc
    if payload is None:
        return None
    try:
        data = json.loads(payload.decode("utf-8"))
    except ValueError as exc:
        raise SheetError(f"{Path(path).name}: its template inputs can't be read ({exc})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("inputs"), dict):
        raise SheetError(f"{Path(path).name}: its template inputs can't be read")
    return data


def flatten_templates(sheet: dict[str, Any]) -> dict[str, Any]:
    """A sheet with its "templates" section written as "<template>.<field>" keys (one column each)."""
    out = {k: v for k, v in sheet.items() if k != "templates"}
    for template, section in (sheet.get("templates") or {}).items():
        if isinstance(section, dict):
            for key, value in section.items():
                out[f"{template}.{key}"] = value
    return out


def sheets_from_file(path: str | Path, fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sheets from a .json, .csv, .tsv or .txt file; relative image paths become absolute
    (relative to the file)."""
    file = Path(path).expanduser().resolve()  # relative image paths are relative to its folder
    if file.suffix.lower() == ".png":  # a template render: the inputs it was made with
        found = inputs_from_png(file)
        if found is None:
            raise SheetError(f"{file.name} is not a template render (it holds no inputs)")
        name, suffix = file.stem, f" - {found.get('template', '')}"
        if found.get("template") and name.endswith(suffix) and len(name) > len(suffix):
            name = name[:-len(suffix)]  # "morpheus - contact_sheet_v.png" was the sheet "morpheus"
        return [absolute(dict(found["inputs"], **{FILE_KEY: name}), fields, file.parent)]
    try:
        text = file.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SheetError(f"Can't read {file.name}: {exc}") from exc
    if file.suffix.lower() == ".json":
        try:
            sheets = sheets_from_data(json.loads(text))
        except ValueError as exc:
            if isinstance(exc, SheetError):
                raise
            raise SheetError(f"{file.name} is not valid JSON: {exc}") from exc
    else:
        sheets = sheets_from_table(text, fields)
    return [absolute(sheet, fields, file.parent) for sheet in sheets]


def absolute(sheet: dict[str, Any], fields: list[dict[str, Any]], base: Path) -> dict[str, Any]:
    """The sheet with its image paths made absolute against ``base``."""
    def fix(path: str) -> str:
        file = Path(path).expanduser()
        return str(file if file.is_absolute() else base / file)

    return map_paths(sheet, fields, fix)


def relative(sheet: dict[str, Any], fields: list[dict[str, Any]], base: Path) -> dict[str, Any]:
    """The sheet with its image paths written relative to ``base`` (with / on every system), so
    it travels with the files; a path on another drive stays absolute."""
    def fix(path: str) -> str:
        try:
            return Path(os.path.relpath(Path(path), base)).as_posix()
        except ValueError:
            return path

    return map_paths(sheet, fields, fix)


def map_paths(sheet: dict[str, Any], fields: list[dict[str, Any]], change: Any) -> dict[str, Any]:
    """The sheet with ``change(path)`` applied to every image path (its template sections too)."""
    kinds = {f["name"]: f["kind"] for f in fields}

    def fix(path: Any) -> Any:
        return change(path) if isinstance(path, str) and path else path

    def fix_item(item: Any) -> Any:
        if isinstance(item, dict) and "image" in item:
            return {**item, "image": fix(item["image"])}
        return fix(item)

    out = dict(sheet)
    if isinstance(sheet.get("templates"), dict):
        out["templates"] = {template: map_paths(section, fields, change) if isinstance(section, dict) else section
                            for template, section in sheet["templates"].items()}
    for key, value in sheet.items():
        kind = kinds.get(key, kinds.get(key.rsplit(".", 1)[-1]) if "." in key else None)
        if kind == "image":
            out[key] = fix_item(value)
        elif kind == "grid":
            if isinstance(value, list):
                out[key] = [fix_item(v) for v in value]
            elif isinstance(value, dict) and isinstance(value.get("items"), list):
                out[key] = {**value, "items": [fix_item(v) for v in value["items"]]}
    return out


def images_in(folder: Path) -> list[Path]:
    return sorted((f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in IMAGE_EXTS),
                  key=lambda f: f.name.lower())


def sheet_from_folder(folder: Path, fields: list[dict[str, Any]]) -> dict[str, Any]:
    """One sheet from one folder: an image goes to the image field its name starts with ("hero.png",
    "Hero_v003.exr" → Hero); a grid takes the images starting with its name, or, when the template
    has one grid, every image left over. ``<Field>.txt`` gives a text field its words, and an
    ``inputs.json`` in the folder has the last say."""
    sheet: dict[str, Any] = {FILE_KEY: folder.name}
    images = images_in(folder)
    used: set[Path] = set()
    image_fields = [f["name"] for f in fields if f["kind"] == "image"]
    grids = [f["name"] for f in fields if f["kind"] == "grid"]
    # Longest names first, so "Hero Detail" isn't taken by "Hero".
    for name in sorted(image_fields, key=lambda n: -len(plain(n))):
        match = next((f for f in images if f not in used and plain(f.stem).startswith(plain(name))), None)
        if match is not None:
            sheet[name] = str(match)
            used.add(match)
    for name in sorted(grids, key=lambda n: -len(plain(n))):
        matches = [f for f in images if f not in used and plain(f.stem).startswith(plain(name))]
        if matches:
            sheet[name] = [str(f) for f in matches]
            used.update(matches)
    left = [f for f in images if f not in used]
    if left and len(grids) == 1 and grids[0] not in sheet:
        sheet[grids[0]] = [str(f) for f in left]
    elif len(left) == 1 and not grids:
        empty = [n for n in image_fields if n not in sheet]
        if len(empty) == 1:
            sheet[empty[0]] = str(left[0])
    for field in fields:
        if field["kind"] != "text":
            continue
        for candidate in folder.iterdir():
            if candidate.suffix.lower() == ".txt" and plain(candidate.stem) == plain(field["name"]):
                sheet[field["name"]] = candidate.read_text(encoding="utf-8-sig").strip()
    extra = folder / "inputs.json"
    if extra.is_file():
        try:
            data = json.loads(extra.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            raise SheetError(f"{folder.name}/inputs.json is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise SheetError(f"{folder.name}/inputs.json: expected an object")
        sheet.update(absolute(data, fields, folder))
    return sheet


def sheets_from_folder(path: str | Path, fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A sheet per subfolder (sorted by name, each named after its folder); a folder without
    subfolders holding images is one sheet."""
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise SheetError(f"Not a folder: {root}")
    subfolders = sorted((d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")),
                        key=lambda d: d.name.lower())
    folders = [d for d in subfolders if images_in(d) or (d / "inputs.json").is_file()]
    if not folders:
        folders = [root] if images_in(root) else []
    if not folders:
        raise SheetError(f"No images in {root.name} or its folders")
    return [sheet_from_folder(folder, fields) for folder in folders]


def file_names(sheets: list[dict[str, Any]], pattern: str, fields: list[dict[str, Any]],
               fallback: str) -> list[str]:
    """A file name (no extension) per sheet, all different: its ``file``, else ``pattern`` with
    {{Field}} replaced by the sheet's words (and {{#}} by its number), else fallback + number."""
    texts = {f["name"] for f in fields if f["kind"] == "text"}
    digits = max(2, len(str(len(sheets))))
    names: list[str] = []
    used: set[str] = set()
    for index, sheet in enumerate(sheets, start=1):
        number = str(index).zfill(digits)
        name = str(sheet.get(FILE_KEY) or "").strip()
        if not name and pattern.strip():
            missing = []

            def word(match: re.Match[str]) -> str:
                key = match.group(1).strip()
                if key == "#":
                    return number
                value = sheet.get(key)
                if isinstance(value, (str, int, float)) and key in texts and str(value).strip():
                    return str(value)
                missing.append(key)
                return ""
            name = re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", word, pattern).strip()
            if missing:
                name = ""  # a name with a hole in it: fall back to numbering
        name = safe_name(name) or f"{safe_name(fallback) or 'Sheet'} {number}"
        candidate, counter = name, 2
        while candidate.lower() in used:
            candidate, counter = f"{name} {counter}", counter + 1
        used.add(candidate.lower())
        names.append(candidate)
    return names


def safe_name(name: str) -> str:
    """A file name safe on every system."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
    return name[:150]
