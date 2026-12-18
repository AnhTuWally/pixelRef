# The `.pxref` scene file

Scenes are readable, diff-friendly JSON in `.pxref` files (files ending in
`.json` open as scenes too). One file holds everything: the node tree,
scene-level plugin data and, by default, the images themselves. This page
describes schema 1, written by pixelRef 1.0.0.

```json
{
  "pixelref_version": "1.0.0",
  "schema": 1,
  "board": {"id": "3f2b8c1e-9a4d-4e7b-b6a1-0c5d2e8f7a90"},
  "thumbnail": {"mime": "image/jpeg", "width": 320, "height": 180, "encoding": "base64", "data": "/9j/4AAQ…",
                "updated": "2026-10-16T21:47:03"},
  "types": {"annotation_text": 1, "group": 1, "image": 1},
  "plugins": {
    "canvas_background": {"background": [23, 25, 29], "pattern": "lines", "grid_size": 64, "pattern_color": null}
  },
  "nodes": [
    {"id": "6f0c…", "name": "Foreground", "type": "group", "parent": null,
     "attrs": {"tags": [], "translate": [0.0, 0.0], "rotate": 0.0, "scale": [1.0, 1.0], "pivot": [0.0, 0.0],
               "visibility": 1, "opacity": 1.0, "locked": 0, "pick_members": 1}},
    {"id": "a81d…", "name": "ConceptArt_01", "type": "image", "parent": "6f0c…",
     "attrs": {"asset": "3f2a…", "path": "", "translate": [250.0, -120.5], "rotate": 15.0, "…": "…"},
     "dynamic": {"rating": {"type": "int", "default": 0, "min": 0, "max": 5}}},
    {"id": "c2e4…", "name": "Note_01", "type": "annotation_text", "parent": "a81d…",
     "attrs": {"text": "Fix the lighting on this edge", "color": [255, 0, 0], "translate": [10.0, 50.0], "…": "…"}}
  ],
  "workspaces": {"version": 1, "current": "1: Board", "workspaces": [
    {"id": "1: Board", "title": "Board", "number": 1, "window_style": null,
     "root": {"tile": "canvas", "name": "Main", "title": "Main", "state": {"camera": {"…": "…"}}, "header": 1},
     "floating": []}
  ]},
  "assets": {
    "3f2a…": {"name": "concept.jpg", "mime": "image/jpeg", "size": 48213, "encoding": "base64", "data": "/9j/4AAQ…"}
  }
}
```

| Key | Meaning |
| --- | --- |
| `pixelref_version` | the version of pixelRef that saved the file. |
| `schema` | the file format version (1). A file with a newer schema is refused (*saved by a newer pixelRef*) rather than half-read. |
| `board` | `{"id": "…"}`: the board's stable id, a version 4 UUID in lowercase with hyphens. Every save stamps it (the app, batch mode, scripts): a board without a valid id gets a new one, saving to the same file keeps it, and *Save As* to another file gives the copy a new one. The copies pixelRef makes itself get their own too (a *Save Package* copy, kept when the same package is saved again) or none (the scene in an editable PNG); recovery snapshots keep it, and importing a board or applying a template never changes the open board's id. It is written first, right after `schema`, so `pixelref.core.scene_file.read_board_id(path)` reads it from the start of the file without parsing anything else. A malformed id counts as none. The id is all the Board Library ever puts in a board file: bins, tags, notes and colours stay in the library's own database, so sending someone a board never shows them how you organised it. |
| `thumbnail` | a small JPEG of the board (longest side 320 px) written by the app on every save, and left out when the board is empty. It comes right after `board`, so `pixelref.plugin_api.read_thumbnail(path)` reads it from the start of the file without parsing the images. The start panel shows it next to recent files; `pxcmd.file.thumbnail(path, save_to="thumb.png")` writes it out. Batch-mode saves don't render one. |
| `types` | the schema version of each node type used. When a type's plugin raises its `schema_version`, its `upgrade(attrs, from_version)` converts nodes saved with the earlier version on load. |
| `plugins` | scene-level data owned by plugins, keyed by plugin id (`canvas_background`…). |
| `nodes` | every node, parents before children. **Sibling order is draw order**, back first. `parent` is the parent's `id`. `attrs` holds every stored attribute (computed ones are not saved). `dynamic` holds the specifications of attributes added with `pxcmd.add_attr`. |
| `workspaces` | the scene's workspaces: `current` is the one shown, each entry has its title, number, window style, tiling `root` (nested `split` / `tabbed` / `stacked` / `tile` specs) and `floating` tiles (see [window-manager.md](window-manager.md#workspaces)). |
| `effect_cache` | processed effect results (lossless WebP, base64) saved by the effects plugin, so heavy effects don't have to be recomputed and still show without the plugin. Only written when the scene uses such effects; see [effects.md](effects.md#speed-and-caching). |
| `links` | a fingerprint of every linked file, keyed by the stored path (see [Linked files](#linked-files)). |
| `package` | `{"id": "…"}` in a scene written by *Save Package*: the id of its files folder's manifest. |
| `assets` | embedded files, keyed by the SHA-1 of their bytes, so identical images are stored once. Only assets that nodes still use are written (every attribute of type `asset`: an image's `asset`, a 3D object's `texture_asset`). |

An image node shows its embedded `asset` when one is set, otherwise the file
at `path`. Embedded OpenEXR files have the MIME type `image/x-exr`.

A movie node plays the file at `path`, or, when `path` is empty, streams
from `url` (a web link to a video file; not a linked file, so it has no
`links` entry). An online video node (`webvideo`) stores its link (`url`,
`provider`, `video_id`, `start` in seconds), its `bookmarks` (a sorted list
of times in seconds, rounded to 0.01; left out when empty), its `title`, its
`aspect` and whether it may be played on other sites (`embeddable`); its
`poster` is an embedded asset, like an image's.

An attribute connection made in the Node Editor is an `attr_connection` node:
`source` and `target` are node ids, `source_plug` and `target_plug` are plug
paths (`opacity`, `translate.x`, `effects/<id>/radius`, `self`) and `enabled`
is 0 or 1. Utility nodes (`math`, `remap`, `condition`, `compose2`, `split2`,
`compose_color`, `split_color`, `time`) are ordinary data nodes. Driven
attributes are saved with their last value, so a pixelRef without the Node
Editor shows the board as it was. The editor's graph set, node positions,
filters and bookmarks are view state in `plugins.hood`.

## Linked files

Every attribute of type `path` (an image's or 3D object's `path`, a 3D
`texture_path`, a movie's `path`, a sequence's pattern) is stored in one of
three forms, chosen on every save:

- **relative** to the scene's folder when the file is inside it (`media/clip.mp4`);
- **`${NAME}/rest`** when it is under a *named root* (*File → Preferences →
  Path Roots…*; the longest match wins). When reading, `NAME` comes from the
  named roots, else from an environment variable, so pipeline variables such
  as `${PRISM_JOB}/assets/robot.gltf` work with no setup. A `${NAME}` written
  by hand or by a tool is kept as long as it resolves;
- **absolute** otherwise.

A board can define variables of its own in `plugins.path_search`:
`{"vars": {"STUDIO_DRIVE": "W:/", "LINUX_PATH": "/mnt/drive"}}`. They work like
named roots (a named root or environment variable of the same name wins), and
a path that is not found is retried under each of them: the part after
`${NAME}/`, the part of a full path below one of the folders, or a whole
relative path.

The `links` section records what each linked file *is*, so it can be found
again when it is not where the path says:

```json
"links": {
  "media/clip.mp4": {"size": 7340032, "qh": "9b1c…"},
  "${PRISM_JOB}/assets/robot/robot.gltf": {"size": 18213, "qh": "…"},
  "renders/shot.####.exr": {"frames": 96, "frame": 1001, "first": {"size": 8841220, "qh": "…"}}
}
```

`size` is the file size in bytes and `qh` the SHA-1 of its first and last
64 KB (quick even for a 4 GB movie). A sequence records its frame count, the
first frame number on disk and that frame's fingerprint. Records are
refreshed on every save; a record whose file is missing at save time is kept.

Opening a board never searches the disk. A stored path is resolved by a fixed
chain: (1) the path itself; (2) the scene's package folder (below), looked up
by fingerprint in its manifest; (3) this machine's memory of files found
earlier by *Find Missing Files* (fingerprint → path, in the user settings
`links/remembered`); (4) otherwise the node shows its "Missing" placeholder.
Steps 2 and 3 only accept a file with the recorded fingerprint, so a
different file with the same name is never used. A file still at its path is
used even if its content changed (the Attribute Editor's Storage row says
*(changed)*). A path found by step 2 or 3 is written into the scene on its
next save, never silently before.

### Packages

*Save Package* writes `<name>.pxref` and a `<name>.files/` folder beside it:

```
Board/
  Board.pxref            paths are plain relative: "Board.files/robot/robot.gltf"
  Board.files/
    manifest.json
    robot/robot.gltf  robot.bin  textures/robot_diffuse.png
    sh010/shot.0001.exr …
    Downloads/clip.mp4
```

Each source folder becomes one subfolder (a model's `.mtl`, `.bin` and
textures keep their place beside it). `manifest.json` lists every file:

```json
{"id": "7f3a9c…", "pixelref_version": "1.5.3",
 "files": [{"path": "robot/robot.gltf", "size": 18213, "qh": "…", "sha1": "…"}]}
```

`sha1` is the hash of the whole file (*Verify Package* checks it). The scene's
`package` section carries the same `id`. The files folder is found as
`<scene stem>.files` beside the scene, else any sibling folder whose manifest
has that id (so it can be renamed), else the folder this machine last saw with
that id (user setting `links/packages`). Because the paths inside are plain
relative ones, older pixelRef versions open a package too, as long as the
scene and its folder travel together.

A `sequence` node is always linked: `path` is the pattern of its frame files
with one `#` per digit of padding (`renders/shot.####.exr`; a single `#` for
unpadded numbers), `first` / `last` the frames played, plus `fps`, `loop`,
`autoplay` and `missing` (`"hold"` or `"black"`).

The exr plugin adds sparse attributes to image and sequence nodes, written
only once changed: `exr_layer` (`""` is the beauty; `"diffuse"`, or
`"part/layer"` in multi-part files), `exposure` (stops), `gamma`, `channel`
(`"rgb"`, `"r"`, `"g"`, `"b"`, `"a"`, `"luma"`) and `colorspace` (the OCIO
input colour space; `""` = the board default). A matte adds `matte_channels`
(the matte as a sum of channels, `"r"`, `"1-r-g"`; absent = no matte),
`matte_layer` (the layer it is read from; `""` the beauty), `matte_invert`
(`true`) and `matte_mode` (`"multiply"` or `"replace"`), each only when set.

A board saved with its colour settings (*Save with this board*) has
`plugins.ocio`: `{"mode": "builtin" | "ocio", "config": "", "display": "",
"view": "", "look": "", "input": ""}`. `config` is a path, an `ocio://` URI
or `""` (`$OCIO`, else OCIO's built-in ACES config); empty names mean the
config's defaults. A config, display or view the opening machine doesn't have
falls back (your config, then the built-in one) with a warning: the board
still opens.

**Snapshots** (`snapshots`, from *File → Take Snapshot…*):
`{"version": 1, "items": […]}`, oldest first. Each item is `{"id", "label",
"auto", "author", "t", "size", "assets", "hash", "board", "thumbnail"}`:
`author` is the OS account (`{"user", "domain", "sid", "machine",
"verified"}`), `t` UTC seconds, `board` the scene JSON without image data,
zlib-compressed and base64-encoded, `assets` the image ids it uses (they stay
in `assets` while a snapshot needs them, even after leaving the board), `hash`
a fingerprint of the board's items and `thumbnail` a small base64 PNG.

**Edit trail** (`edit_trail`): who edited each item, when and how, without
values. `{"version": 1, "users": [identity, …], "items": {node id: [[user
index, t, kind, count], …]}}`, oldest first, at most 50 entries per item plus
the one that created it. Kinds: `created`, `duplicated`, `pasted`, `moved`,
`transformed`, `cropped`, `edited`, `renamed`, `reparented`, `restacked`,
`restored`, `undone`, `redone`. Entries of items no longer on the
board (and in no snapshot) are dropped on save. *Export Clean Copy…* writes
the board without either section.

While a board is shared, a small `~<name>.pxref.live` file sits next to it
(hidden on Windows) naming the app that saves it; see
[collab.md](collab.md). It is not part of the board and is removed when
sharing ends.

Other top-level keys are kept as they are, so tools can add their own
sections without pixelRef dropping them.

**Unknown node types.** Nodes whose type no active plugin provides keep their
attributes and type version and are written back unchanged. Disabling or
uninstalling a plugin never loses data.

**Atomic loading.** A file is parsed into a scratch scene first. If anything is
wrong, the open scene stays as it was and the error is reported (a
`SceneError`):

- a file that isn't JSON: *Not a pixelRef scene file*;
- a file with a `schema` newer than 1: *saved by a newer pixelRef*;
- a parent cycle, invalid attributes or a malformed `nodes` list.

## Embedded in PNG exports

An exported PNG can hold a `.pxref` document (schema 1, with its `assets`) of the
exported nodes in a private ancillary chunk `pxRF`: the 4 bytes `PXR1`, then the
zlib-compressed JSON text. Roots are in world space and linked images are embedded.
Readers cap the inflated size (768 MB), nodes (50,000), nesting (64) and images.
See [architecture.md](architecture.md#files).

## Undo snapshots

Undo stores the same JSON without `assets`, in compact form. Embedded image
data stays in memory, so undo steps stay small even on boards with large
images.
