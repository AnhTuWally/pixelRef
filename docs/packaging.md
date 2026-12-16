# Python packages and the standalone build

pixelRef runs on PySide6, plus OpenEXR and numpy for EXR images and
OpenColorIO for their colour management (imported only when an EXR is
decoded). Plugins that need more (scipy for heavy image
effects, say) declare it in `plugin.toml` (see [plugins.md](plugins.md#python-packages)).
Their users install it from the Plugins window, never from a terminal. This
page covers how that works, and how the standalone executable is built.

## The managed package folder

Packages installed from *Window → Plugins… → Python packages* go into a folder
pixelRef owns:

```text
<root>/py313-win-amd64/            one folder per Python version and platform
    site-packages/                 on sys.path, after the app's own packages
    site-packages.new/             a rebuilt folder, swapped in at the next start
    wheels/                        .whl files installed from disk, kept for rebuilds
    packages.json                  what the user asked for, and for which plugins
```

`<root>` is `%LOCALAPPDATA%\pixelRef\python` on Windows (local, not roaming:
compiled packages belong to one machine), `~/Library/Application
Support/pixelRef/python` on macOS and `$XDG_DATA_HOME/pixelRef/python` (or
`~/.local/share/…`) elsewhere. `$PIXELREF_PACKAGES_DIR` overrides it; the
tests use that.

There is one folder per Python version because a compiled package (numpy)
only works with the Python it was built for. When an update of pixelRef
brings a newer Python, the new version adopts the old folder's
`packages.json` and reinstalls everything in the background on first start.

### How changes are made

`packages.json` is the source of truth. pip's `--target` mode can't uninstall
or upgrade cleanly, and Windows locks compiled files that are in use, so:

- **Adding a package** installs it into a scratch folder, then moves it into
  `site-packages`. Packages already there keep their files. No restart is
  needed: the plugins waiting for it activate at once.
- **Removing or updating a package** rebuilds the whole folder from
  `packages.json` into `site-packages.new`. If none of the packages is loaded
  in the running app, the new folder is swapped in at once. Otherwise the swap
  happens at the next start, before any plugin is imported, and the Plugins
  window says *Restart pixelRef to finish*.
- Only prebuilt wheels are installed (`--only-binary=:all:`). Nothing is
  compiled on the user's machine, and no package build scripts run.
- `PySide6`, `shiboken6`, `pip` and `pixelref` can't be installed into the
  folder: a managed copy would shadow the app's own.
- Failures are explained in plain words ("No internet connection", "This
  package has no version for this computer…"). pip's full log is under
  **Details**.

The same operations are commands, for scripts and batch mode:
`pxcmd.packages.list()`, `.needed()`, `.info()`, `.install(…)`,
`.install_missing(plugin_id=None)`, `.install_file(path)`, `.update(names=None)`
and `.remove(names)`.

### Offline installs

- A plugin can ship wheels in a `wheels/` folder next to its `plugin.toml`.
  pip looks there first (`--find-links`), so its packages install without
  internet.
- **Install from file…** installs a downloaded `.whl`. The file is copied into
  `wheels/`, so later rebuilds still find it.
- pip honours the usual `HTTPS_PROXY` / `PIP_INDEX_URL` settings.

## Fully portable mode

By default pixelRef keeps settings, plugins, recovery files, caches and managed packages in the usual
per-user folders. To keep **everything beside the program** (a USB stick, a shared folder), put a
`portable.toml` next to `pixelRef.exe`:

```toml
[portable]
enabled = true
data_directory = "user-data"     # optional: a plain folder name inside the program's folder
```

Then, under `user-data/`:

```text
settings/pixelRef.ini     the settings (instead of the registry / plist / ~/.config)
config/                   keymap.toml
data/                     your plugins (plugins/), recovery files, plugin activity log
cache/                    effect caches
python/                   managed Python packages (one folder per Python version and platform)
boards/                   where new scenes are saved by default (a folder you choose still wins)
```

- Everything is found relative to the program's folder, never the current directory. Move the whole folder
  and it keeps working. `portable.toml` is optional and yours: unzip a new release over the old one, or let
  an update replace the program, and `portable.toml` and `user-data/` stay as they are.
- **Opt-in and not migrated.** Turning it on starts with empty settings and plugins; nothing is copied from
  (or deleted in) the per-user folders. Copy what you want by hand.
- A `portable.toml` that can't be used (bad TOML, an absolute path, `..`, a name the program uses) is
  ignored with a logged warning and the per-user folders are used, rather than guessing a location.
- Running from source (`python -m pixelref`) is never portable. Neither is an AppImage: its program folder
  is read-only. Use the `.tar.gz` on Linux.
- `$PIXELREF_PACKAGES_DIR` still overrides the package folder.
- The folder must be writable. If the settings folder can't be created pixelRef still starts and keeps
  settings in the usual place for that run.
- Compiled packages are machine-specific: the per-version/platform folders keep a stick moved between
  Windows and Linux from loading the wrong binaries, but reinstall the packages on each.

## The standalone executable

```text
pip install -r packaging/requirements-build.txt
python packaging/build_exe.py           # build dist/pixelRef/, then smoke-test it
python packaging/build_exe.py --test-only
```

The result is one folder:

```text
dist/pixelRef/
    pixelRef.exe         the app (windowed)
    pixelref-cli.exe     the same app with a console: --batch scripts, --run-pip
    _internal/           Python, Qt and pixelRef, shared by both
        updater/         the update helper: pixelref-updater.exe with its own _internal/ (see below)
```

Choices made in `packaging/pixelref.spec`:

- **One folder, not one file.** A one-file exe unpacks itself to a temp
  folder on every launch: slow starts, and antivirus false positives.
- **pip is bundled**, with its certificates. There is no `python -m pip` in a
  frozen app, so the package manager runs `pixelref-cli.exe --run-pip …`. That
  is pixelRef's own Python, so pip picks wheels that match it. The console
  twin is needed because the windowed exe has no stdout for pip's log. pip is
  bundled as plain files, not inside the archive, because its vendored
  `distlib` can't find its resources there.
- **The whole standard library is bundled.** PyInstaller normally drops
  modules the app doesn't import, but packages installed later do import them
  (numpy needs `ctypes`, `unittest`…).
- **Unused Qt is left out**: Qt PDF, the virtual keyboard, the software OpenGL
  fallback, Qt's translations and Qt WebEngine's debug resources (`*.debug.pak`,
  about 80 MB on Windows that only debug builds of Qt read). Qt Quick/QML stay:
  Qt WebEngine needs them.
- **Nothing that looks like malware to a scanner.** No packer (UPX), no
  self-extracting exe, no obfuscation; a bootloader compiled for this build
  instead of the one every PyInstaller app shares; version details on every exe;
  a zip and an installer with standard compression. Keep it that way when making
  builds faster or smaller.

`build_exe.py` then runs the *built* executables, because what breaks when
frozen only breaks when frozen. It prints four steps:

1. the bundled pip runs;
2. batch mode starts with every built-in plugin active, installs a package
   (offline, from a wheel the test builds) into the managed folder and
   imports it, and imports standard-library modules pixelRef never uses;
3. the UI kernel starts offscreen, imports an image and renders it, with all
   the image formats available;
4. the size of the built folder (a report, not a check).

The update helper (`packaging/updater/helper.spec`, entry point `helper_main.py`) is built first into
`dist/pixelref-updater/` and bundled as plain files in `_internal/updater/`. It is deliberately separate from the
app: its own Python runtime and `cryptography`, no Qt, pip or plugins (about 30 MB on Linux), because the app copies
it to `.pixelref-update/helper/<id>/` and runs it from there while the app's own files are replaced. A
test (`tests/test_update_packaging.py`) keeps its imports Qt-free. `build_exe.py` fails the build if the helper is
missing or doesn't run; smoke step 5 runs it in place (it must refuse to install while installing is disabled)
and from an install-shaped folder (it must find its install and report nothing to recover). Installing from inside
pixelRef stays unavailable until the flag is switched on; see
[update-release-process.md](update-release-process.md#status-and-go-live-checklist).

Before distributing builds, sign the executables. Windows SmartScreen and
antivirus tools treat unsigned PyInstaller apps with suspicion.

Both executables carry a Windows version resource (product name and version,
read from `pixelref/__init__.py`). It is what Properties → Details and the
"Open with" list show.

## Linux downloads

Releases have a `.tar.gz` (`dist/pixelRef/` as it is) and an AppImage (the same folder as one file that runs by
itself). GitHub builds both: `.github/workflows/linux-build.yml`, which `release.yml` calls. To get a build without
a release, use Actions → *Linux build* → *Run workflow* and download the `linux` artifact.

```text
python packaging/build_exe.py --appimage --max-glibc 2.34      # what the workflow runs
python packaging/build_exe.py --smoke-only FILE                # test a finished .tar.gz or .AppImage
```

- **Built on AlmaLinux 9.** A build runs only on systems with at least the glibc of the machine that made it, so
  one made on a current desktop fails elsewhere. 2.34 is the oldest the PySide6 and cryptography wheels allow;
  `--max-glibc` fails the build when a file needs more.
- **Some libraries are left out on purpose** (`SYSTEM_LIBS` in `pixelref.spec`): the C++ runtime, OpenGL, X11,
  Wayland, ALSA, fontconfig and a few more. The user's graphics driver uses them too, and our older copies could
  stop it from loading. Every desktop has them. On a bare system, install what the workflow's `setup` lines list.
- **libva is in `_internal/fallback/`**, used only on systems without their own: Qt's video library can't load
  without it, and the system's copy is the one that fits the graphics driver (`packaging/launcher.py`).
- **No `release-inventory.json` and no update helper.** Linux copies announce a new version and open the release
  page; they don't install it.
- **An AppImage's folder is different at every start**, so anything that has to find pixelRef again uses
  `core.paths.launch_executable()`, which is the `.AppImage` file there.
- **Programs pixelRef opens** (browser, file manager) don't inherit its library and Qt plugin paths
  (`core.paths.release_child_environment()`). Qt WebEngine's own process does need them:
  `packaging/linux/webengine-process.sh` takes its place and starts it with them.
- **`packaging/linux/`** has the menu entry, the `.pxref` file type, `AppRun` and `install-desktop.sh`.

The workflow then runs the finished files on Ubuntu 22.04 and 24.04, Rocky 9, Debian 12, Fedora and Arch, on a
virtual X11 screen. It can't check real graphics drivers, Wayland or sound: try those by hand on a beta.

## Windows integration and the installer

pixelRef can set itself up in Windows for the current user. This needs no
administrator rights:

- `.pxRef` files get pixelRef's icon and open with it when double-clicked.
  This uses the ProgID `pixelRef.Scene` under `HKCU\Software\Classes`.
- pixelRef is listed under **Open with** for the images, movies, 3D models and
  Markdown files a board can hold (`MEDIA_EXTS` in `winshell.py`). Each type gets
  a `pixelRef.Media` value under its `OpenWithProgids` key, and an entry in
  `Applications\pixelRef.exe\SupportedTypes`. A type's default value is never
  written, so pixelRef doesn't take over as the default app.
- A **Start menu** shortcut makes pixelRef appear in Windows search. Users can
  pin it from there (right-click → Pin to taskbar). Windows doesn't let apps
  pin themselves to the taskbar.
- An optional **desktop** shortcut.

All of this is done in one place, `pixelref/core/winshell.py`, which has three
callers:

| Caller | When |
| --- | --- |
| `pixelref-cli shell register [--desktop] [--no-start-menu] [--exe PATH]` | the installer; scripted deployment |
| The first-launch offer | once, on the first start of a standalone, non-portable copy that isn't set up yet |
| Help → Windows Integration… | any time: set up, change the shortcuts, or **Remove** |
| "Set up pixelRef for Windows…" link on the empty-board card | while not set up; its **Hide** link removes it for good |

`pixelref-cli shell unregister` removes the association, the "Open with" entries
(only pixelRef's own values, and keys that leaves empty) and the shortcuts, and
`pixelref-cli shell status` shows what is set up. What was written is recorded
under `HKCU\Software\pixelRef\ShellIntegration`. If a registered copy is
moved, it follows itself on its next start, as long as the old path no longer
exists. A registered copy that lacks some of the "Open with" entries, because an
older version set it up, adds them on its next start and leaves the shortcuts
alone. Portable copies do neither by themselves.

When a plugin gains a file type, add it to `MEDIA_EXTS` and to `pixelref.iss`;
`tests/test_winshell.py` fails while they differ.

If a user once chose another app for `.pxRef` through "Open with → Always",
Windows keeps that choice. They can change it back in Settings → Default apps.

### Opening files in the running pixelRef

When a `.pxRef` file is opened from Explorer while pixelRef is already running,
the file is handed to that pixelRef (`pixelref/ui/single_instance.py`, a local
socket per user and per copy). It follows **File → Open on Double-Click**:
either the current window, asking about unsaved changes first, or a new window.
`--new-instance` skips the hand-over, and so do windows started by "Open in New
Window".

Media files are handed over the same way and follow the same preference, but they
are added to the open board instead of replacing it, so nothing is asked. See
[Opening files with pixelRef](user-guide.md#opening-files-with-pixelref).

### The installer

`build_exe.py` also builds `dist/pixelRef-v<version>-windows-x64-setup.exe`
from `packaging/installer/pixelref.iss` when [Inno Setup 6](https://jrsoftware.org/isinfo.php)
is installed. Pass `--installer` to make a missing Inno Setup an error; the
release workflow does this.

- **Per-user install.** It installs to `%LOCALAPPDATA%\Programs\pixelRef`
  (`PrivilegesRequired=lowest`). That folder belongs to the user, so in-app
  updates keep replacing files there as they do in an unzipped copy. The
  uninstaller's own `unins000.*` files sit at the top level, which the updater
  never touches.
- **Same setup as the zip.** The installer uses native Inno Setup `[Icons]` and
  `[Registry]` entries to write the same `.pxRef` association, "Open with" entries,
  Start menu / desktop shortcuts (when ticked), and `ShellIntegration` state as
  `pixelref-cli shell register`. Inno Setup removes those shortcuts and registry
  entries on uninstall. An uninstaller only knows what its own setup wrote: if an
  older setup installed pixelRef and an in-app update added the "Open with" entries,
  choose Help → Windows Integration… → **Remove** before uninstalling, or run the
  newer setup first.
- **Releases.** The setup exe is published next to the zip. Updates still use
  the signed zip. The setup exe isn't in the signed manifest, and it isn't
  Authenticode-signed, so expect a SmartScreen warning until it is.
