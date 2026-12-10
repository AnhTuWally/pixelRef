# Design notes: colour management, where to go next

Status: **all four phases done (2026-12-10); dither tried and backed out (see Phase D).** A pipeline review of the OCIO system found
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

## Phase C: one LUT engine (done 2026-12-10)

**Problem.** The *LUT (.cube)* effect used `ocio/cube.py` (numpy, trilinear); a board or
image LUT uses OCIO's `FileTransform` (best interpolation). The same `.cube` looked slightly
different in the two places. `cube.py` also ignored `LUT_IN_VIDEO_RANGE` and refused
Resolve's 1D shaper + 3D cubes.

**Checked before building.** OCIO 2.6 reads Resolve's shaper + 3D cubes, but *refuses*
`.cube` files with `LUT_IN_VIDEO_RANGE` / `LUT_OUT_VIDEO_RANGE` (neither of its cube readers
knows the tags). So the fallback can't only be for machines without OCIO.

**Built.**
- `ui.effect_lut`: the effect's LUT through OCIO (`config.file_lut_cpu`, a raw config, kept per
  file stamp, tetrahedral), else `cube.py`: without OCIO, and for the files OCIO refuses. The
  file picker already offered every format.
- `cube.py` now reads shaper + 3D cubes (each part with its own input range) and the video
  range tags (legal range 64…940 of 1023, mapped to and from full range: an assumption about
  Resolve's meaning, which no spec pins down).
- The effect is called *LUT* (*Add LUT Effect…*); its id `lut` is unchanged, so saved boards
  load.
- Tests: the effect equals OCIO for a `.spi1d` (an OCIO-only format) and a shaper cube; a video
  cube falls back to `cube.py`; `cube.py`'s shaper, ranges and video tags on their own.

## Phase D: film and precision (done 2026-12-10, except dither)

- **Video-range DPX (done).** Video DPX was read as full range. Now the header's reference
  low/high data codes (offsets 784 and 792) set its black and white when they're plausible
  (spanning at least half the code range); else video is legal range (16…235 scaled to the bit
  depth: 64…940 at 10 bits) and sRGB full range. Log and linear frames are untouched (the
  Cineon curve has its own black and white). Applied before the curve, so it holds for code
  values sent to OCIO too. The format line says *legal range*.
- **8/16-bit linear input (done).** A scene image tagged with a linear space skips the 65³ LUT
  and runs the exact transform. **Checked:** on a 16-bit shadow ramp the LUT was 413 16-bit
  levels off, the exact transform 0.5.
- **Wide-gamut ICC profiles (done).** A scene image whose profile no OCIO space matches is
  converted by Qt to linear Rec.2020 as float (`RGBA32FPx4`; **checked**: a ProPhoto green
  outside sRGB keeps its value, slightly negative channels included, where 8-bit sRGB crushed
  it to 0, 255, 0), then OCIO from *Linear Rec.2020*. The picker shows the stored value under
  the profile's name and its linear value through the same route.
- **Dither in the EXR path: tried, backed out.** An ordered 4×4 dither before the 8-bit
  quantise did remove the bands in dark gradients, but it also patterns every *flat* colour
  that falls between two levels (0.18 grey at 46.3 became a 46/47 mix). Nine tests caught it:
  they check that pixelRef shows exactly the value OCIO computes, rounded. For a reference
  board, predictable displayed values (the picker's *As shown*, matching OCIO and Nuke) matter
  more than smooth dark gradients. If banding ever matters more, make it a preference, off
  by default, or keep the EXR path at 16 bits on 10-bit displays.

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
| C | one LUT engine | done | low |
| D | video range, 16-bit linear, ICC (dither backed out) | done | low |
