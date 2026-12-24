# Updates

pixelRef can tell you when a newer version exists. **In the app today that is all it does**: it never
downloads, installs or changes any file. Release verification (M2) and verified download and staging
(M3) exist as tested library code (see [update-security.md](update-security.md)) but are not connected
to the UI; the activation helper (M4) exists but is disabled behind a build flag. Health checks, crash recovery and manual rollback (M5) exist as tested library code. Installing is still off in released builds (flag off, no release key). A rehearsal on Windows with a throwaway key and test builds passed (see [update-security.md](update-security.md#windows-rehearsal-2026-11-02)); the real key, the GitHub pipeline and code signing are outstanding.

## What runs now (M1: discovery)

- About once a day (with jitter) a background thread reads the public release list of
  `AnhTuWally/pixelRef` on GitHub. The request is a plain HTTPS GET: no user identity, document
  names or board content, and a generic `User-Agent`.
- When a newer eligible release exists the status bar shows **Update available: x.y.z**. Click it
  for the notes, a link to the release page, **Later** and **Skip This Version**.
- The first automatic check that finds a version also shows a toast for it, with a **Details**
  button, once per version (`updates/announced_version`). A skipped version is never announced.
- The found version is saved as `updates/pending_version` (cleared by an "up to date" answer, and
  when it is skipped or no longer newer than the running copy). The check result itself lives only in
  memory, so while a version is pending the check a few seconds after launch runs even inside the
  daily interval; otherwise the status-bar note would vanish after a restart until the next day.
- **Help → Check for Updates…** checks now, even if automatic checks are off.
  **Update Settings…** (command search) holds the automatic-check switch, the Stable/Beta channel and
  the last successful check.
- Failures are reported as what they are (offline, rate-limited, unreadable answer). They are
  never shown as "up to date", never interrupt your work and never open a dialog by themselves.
- `PIXELREF_FAKE_UPDATE=99.0.0` (for trying the experience) makes every check answer that this
  version is available, without the network. The toast shows on every launch and nothing about the
  check is saved, so the real schedule is unaffected. A tag with `-` (`99.0.0-beta.1`) is a
  pre-release and shows only on the Beta channel.
- `PIXELREF_DISABLE_UPDATE_CHECK=1` disables the automatic check. The app works the same with no
  network, or with the Updates plugin disabled in the Plugins window.

### Cost of the launch re-check

While an update is pending, every launch makes one extra GitHub request. That is accepted for now:
it stops once the user updates or skips the version, and a failed check is silent. The one setting
where it matters is many installs behind one public IP (a studio): GitHub allows 60 anonymous
requests an hour per IP, so busy launches could hit the limit, and checks then fail quietly until it
resets. If that becomes a problem, two ways to remove or soften it:

- **Show the note from the saved version, fetch on click.** At launch, show
  **Update available: x.y.z** from `pending_version` with no request; fetch the release only when the
  user clicks, then open the dialog (or say the release is gone and clear the note). Zero launch
  requests, and the note also shows offline. Costs a "saved only" state for the note and a wait on click.
- **Conditional requests.** Send the last answer's `ETag` as `If-None-Match`; GitHub answers
  `304 Not Modified`, which it says does not count against the rate limit (unverified for
  anonymous requests). Still one request per launch, but cheaper; little code.

## Rules

- Versions are compared as semantic versions (`1.10.0` > `1.9.0`; `1.0.0-beta.2` < `1.0.0`).
- Stable users see stable releases only. Beta users also see pre-releases.
- A release that publishes `pixelRef-v<version>-<os>-<arch>.zip` archives but none for this
  computer is skipped. A release with no archives is offered as a link only.
- A copy running from source (`python -m pixelref`) is discovery-only. Nothing ever rewrites it.
- Release metadata from GitHub is untrusted: only `https://github.com` / `api.github.com` URLs are
  accepted, notes are shown as plain text, and sizes and counts are bounded.

## Code

`pixelref/core/updates/` is Qt-free (`versions`, `models`, `discovery`, `preferences`); the
plugin `pixelref/builtins/updates/` is the UI. Settings keys: `updates/check_enabled`,
`updates/check_interval`, `updates/channel`, `updates/auto_download`,
`updates/last_successful_check`, `updates/last_attempt`, `updates/dismissed_version`. They are
conveniences, never security or transaction state.

## Installing from inside pixelRef (PR-08, off in this build)

The update dialog can offer **Download**, then **Update & Restart**, but only when every condition in
`flow.assist_status` holds: the feature flag `install.ASSISTED_INSTALL_ENABLED` is on, this is a standalone
copy (never source), a release key is embedded, the update helper is bundled in the app, the platform is
supported (Windows x64) and pixelRef's folder is writable. Today the flag is off and the helper is not
bundled, so the dialog offers exactly what it did before: the notes and a link to download by hand. The
reason is shown in the dialog and under *Update Settings…*.

With everything enabled the stages are:

1. **Available**: notes (plain text), *Download*, *Later*, *Skip This Version*, and the manual link, always.
2. **Downloading**: progress and *Cancel Download*; the UI stays responsive (a worker thread). The signed
   manifest is fetched first and verified, then the archive is downloaded, verified, staged and
   *preflighted*, which includes the ownership check. A conflict (an unknown file in a program folder)
   is reported in words and nothing is left staged.
3. **Ready**: shown only after all of that succeeded. *Update & Restart*.
4. **Update & Restart**: first looks for other programs running from pixelRef's folder
   (`core/updates/processes.py`) and lists them by name, PID and parent, with *Close Connections*, *Retry* and
   *Cancel*. Only AI assistant connections (`pixelref-cli.exe mcp`) can be closed from there; other windows and
   scripts may hold unsaved work, so they are left to you. It then re-runs the preflight, starts the helper (which only waits for pixelRef to exit),
   then runs the app's normal close flow, including the unsaved-board prompts. If you cancel that prompt the
   helper is stopped and nothing has changed. The app never closes or restarts by itself.
5. **After the restart**: the new version acknowledges itself (commit) about two seconds after start. A
   one-time message says it was installed, or that it did not work, why, and that the previous version was
   restored.

**Roll Back to Previous Version…** (command search) restores the previous release from the backup the
last update kept. It warns that only the program is rolled back, never boards, settings, plugins or scripts.

**At every start** a frozen app first calls `flow.startup_gate`, before any UI. With no unfinished update it
does nothing. With an update awaiting acknowledgment it lets the app start (twice at most); an interrupted
or repeatedly failing one hands over to the helper's `recover` and exits. If no helper is available it starts
normally and shows how to recover by hand. It never raises: a broken updater cannot stop pixelRef starting.
