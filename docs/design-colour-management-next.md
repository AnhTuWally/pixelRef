# Design notes: colour management, where to go next

Status: **Phases A and B done (2026-12-10); C, D planned.** A pipeline review of the OCIO system found
eight issues. The four that gave wrong pictures with no way round them are fixed (`80dd861`;
changelog *Fixed — Colour management*):

1. log DPX / Cineon reach OCIO as code values when their input space is an encoding;
2. EXRs default to `scene_linear` with the built-in configs (their `.exr` → ACES2065-1 rule
   is skipped);
3. one input colour space order for every format (own → board rule → config file rule →
   board default → format default);
4. a look goes on top of the view's own looks instead of replacing them.

The rest is planned below in four phases, cheapest and safest first. Every fact marked
*checked* was measured against OCIO 2.6 and the built-in `cg-config-v5.0.0_aces-v2.1`
config, not taken from memory.

## Phase A: quick wins (done 2026-12-10)

Built as planned, with two changes: the monitor hint is the *Display* list's tooltip (not an
extra status line), and the viewer button shows *HDR* next to the view name.

### A1. Mark HDR displays

**Problem.** The board is drawn as 8-bit SDR, but the display menu lists every display the
config has. Picking *Rec.2100-PQ* shows PQ code values on an SDR screen (washed out), with
no warning.

**Checked.** OCIO tags each display colour space with an encoding: in the built-in config
`hdr-video` for *Rec.2100-PQ* and *ST2084-P3-D65*, `edr-video` for *Display P3 HDR*,
`sdr-video` for the rest. So no name-guessing is needed.

**Plan.**
- `config.py`: `is_hdr_display(config, display)`: the encoding of the default view's colour
  space (`view_colorspace`) is `hdr-video` or `edr-video`.
- `ui.py` / `widgets.py`: HDR displays go last in the Display menu under a separator, with an
  "(HDR)" suffix. Choosing one puts a warning in the panel's status line: *the board is SDR;
  this display's picture is meant for an HDR screen*.
- `ocio.info` gains `hdr_display: bool`, so scripts and the render CLI can tell.
- Tests: the built-in config's three HDR displays are flagged and the five SDR ones aren't;
  the status line warns.

**Decided (2026-12-10): mark and warn**, not hide: someone checking what an HDR
deliverable's code values look like may want them.

**The monitor.** Displays are picked by hand; pixelRef never reads the OS monitor profile.
Add one line under *Display*, shown when it isn't *sRGB - Display*: *pick the display your
monitor is calibrated to; on most desktops that's sRGB*. **To check on a Mac before saying
more:** whether Qt windows there are sRGB-tagged and converted by the OS (then *Display P3 -
Display* would convert twice). Not testable on this Linux machine.

### A2. Bake 3D LUTs 2.5× faster

**Problem.** `config.bake` fills its 65³ LUT one `setValue` call at a time: **checked** at
720 ms per processor, paid on a worker thread for each new (plan, bit depth), e.g. the first
PNG shown after a view change.

**Checked.** `Lut3DTransform.setData` with the grid in *blue-fastest* order gives an
identical LUT (max difference 0) in 290 ms. (Red-fastest, the order `bake` evaluates in
today, is wrong for `setData`.)

**Plan.** In `bake`, evaluate the grid blue-fastest and pass it to `setData`. No behaviour
change; the existing display-image tests cover it, plus one test that the baked LUT matches
the processor at the grid points.

### A3. Luma from the working space's real primaries

**Problem.** The *Luminance* channel uses `config.getDefaultLumaCoefs()`. The built-in config
reports Rec.709's (0.2126, 0.7152, 0.0722) though its working space is ACEScg, and the
weights are applied to pixels still in their input space.

**Checked.** The config's `cie_xyz_d65_interchange` role is *display-referred*: going there
from ACEScg goes through the view (tone mapping), so it is no use for luma. Going to the
`aces_interchange` role (ACES2065-1, scene-referred) and taking the Y row of the standard
AP0 → XYZ matrix gives ACEScg's exact weights (0.2722, 0.6741, 0.0537). For linear Rec.709 it
gives (0.2153, 0.7160, 0.0687): close, not exact, because of the white-point adaptation from
D65 to the ACES white.

**Plan.**
- `config.py`: `luma_weights(config, space)`, cached per (config, space): via
  `aces_interchange` when the config has that role, else the config's default coefficients
  (as today).
- `decode.view_transform`: weights for the pixels' *input* space, not the config's reference.
- Tests: ACEScg input → AP1 weights to 4 decimals; a config without the role → its own
  coefficients.

## Phase B: exposure in linear light (done 2026-12-10)

**Problem.** Exposure multiplies the pixels in their *input* colour space before the view
(`decode.view_transform`). That's right for linear input, wrong for a float image tagged
with a log space (exposure must scale light, not log codes). Film frames read as code
values are already fine: they are converted to scene-linear first.

**Checked.** An `ExposureContrastTransform` (linear style) between
`ColorSpaceTransform(input → scene_linear)` and the view works, and can be made *dynamic*: one
processor, exposure set per use, no rebuild.

**The catch.** Processors are cached and shared between decode threads (`_processors`), and a
dynamic property is mutable state on the CPU processor. Two images with different exposures
decoding at once would race. Options:

1. Exposure in the processor cache key, no dynamic property: correct and simple; one more
   processor per exposure value (cheap for float images, but each one is a fresh 290 ms bake
   for 8/16-bit images, which have no exposure today anyway).
2. A dynamic processor per thread (thread-local copies of the shared `Processor`'s CPU
   processor): no rebuilds while scrubbing, more code.

**What was built instead (done 2026-12-10): neither.** For a *linear* input space the numpy
multiply already is exposure in scene-linear: colour space matrices and scaling commute. Only
*encoded* inputs were wrong. So those pixels are converted to `scene_linear` once, when they
enter the float cache (`ExrReader.converted`, `Display.space_kind`), the same mechanism the
log-DPX fix uses, and `scene_linear` becomes their input space for the view. Exposure,
channel isolation, luminance, the linear-light downscale and the scopes then all work on
light, with no processor per exposure value, no dynamic property and no thread question.

- A space's kind (data / linear / encoded) comes from `isColorSpaceLinear`, cached. Data
  spaces (Raw) are never converted: they pass through the view untouched. This also fixed a
  bug in the log-DPX fix: a DPX set to Raw went through the view.
- The converted pixels are made from the cached stored ones, so switching between two log
  spaces converts again without reading the file.
- The picker still shows the value the file stores (converted back for the readout).
- Cost: one OCIO pass over a log-tagged image when it's first shown, and its stored and
  converted pixels both kept in the float cache.
- The viewer *gamma* stays where it is (after the view, on display values, like Nuke's
  viewer gamma).
- Tests: a log-tagged image at +1 stop matches OCIO's own (log → linear ×2 → view) in
  ACEScct and ACEScc, with no file read between them; a linear one as before; a Raw DPX
  shows its code values.

## Phase C: one LUT engine (medium)

**Problem.** The *LUT (.cube)* effect uses `ocio/cube.py` (numpy, trilinear); a board or
image LUT uses OCIO's `FileTransform` (best interpolation). The same `.cube` looks slightly
different in the two places. `cube.py` also ignores `LUT_IN_VIDEO_RANGE` and refuses
Resolve's 1D shaper + 3D cubes.

**Plan.**
- The effect applies its LUT through OCIO when OCIO is installed (`FileTransform`,
  tetrahedral, on the display pixels as today), with `cube.py` kept as the fallback without
  it. Every format OCIO reads then works in the effect (`.3dl`, `.csp`, `.clf`…): widen its
  file filter to `LUT_FILTER`.
- Rename the effect *LUT* (its id `lut` stays, so saved boards load).
- Tests: the effect and a board LUT give the same pixels for one `.cube`; a 1D + 3D cube
  loads; the fallback path still works with OCIO hidden.

## Phase D: film and precision (small each; do when a show needs them)

- **Video-range DPX.** 10-bit video DPX is usually legal range (64–940) but is read as full
  range. The image element header has reference low/high code values (offsets 784 and 792):
  scale by them when set, else by the transfer (video → legal). Test with a written legal-range
  DPX.
- **16-bit linear through the bake.** For *linear* 16-bit input the 65³ LUT is off by up to
  1.3 8-bit levels in the shadows (**checked**: 337 16-bit levels; encoded input stays within
  about a quarter of a level). Skip the bake when the input space is linear
  (`isColorSpaceLinear`) and run the exact processor at float precision: rare enough that
  the speed doesn't matter.
- **Wide-gamut ICC profiles.** A scene image whose embedded profile isn't in
  `PROFILE_SPACES` is converted to sRGB by Qt before OCIO, clipping out-of-sRGB colours.
  Convert it to a linear wide space as float instead (Qt can target linear Rec.2020 in
  `RGBA32FPx4`), then OCIO from *Linear Rec.2020*.
- **Banding in the EXR path.** It quantises to 8 bits without dither; dark gradients through
  ACES 2.0 band. Add a small ordered dither (±0.5 level) before quantising. Check it doesn't
  show at 1:1 on flat colours, and that pixel tests allow ±1.

## Not planned (recorded so they aren't re-discovered)

- **Real HDR output** (an FP16 / scRGB surface): only if reviewing HDR deliverables on the
  board becomes a need. A1 covers the honest-SDR part.
- **Film frames converted at full resolution.** Film frames read as code values are
  converted to linear before downscaling, so levels average linear light, at the cost of one
  full-resolution OCIO pass per file. Fine unless profiles say otherwise.
- **Display images through *Instead of view* LUTs.** A display image with a replace-view LUT
  is converted from display-referred sRGB into the LUT's (usually scene-referred, log)
  space, through the config's default view transform backwards. Legal OCIO, rarely what
  anyone wants: refusing the combination with a note is an option if it confuses someone.

## Order and size

| Phase | Items | Size | Risk |
| --- | --- | --- | --- |
| A | A1 HDR displays, A2 bake speed, A3 luma | done | low |
| B | exposure in linear light | done | low (simpler than planned) |
| C | one LUT engine | ~1 day | low |
| D | video range, 16-bit linear, ICC, dither | ½ day each | low |
