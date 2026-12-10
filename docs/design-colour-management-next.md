# Design notes: colour management, where to go next

Status: **ideas, not scheduled (2026-12-10).** A review of the OCIO system from a VFX pipeline
point of view found eight issues. Four were fixed straight away (see the changelog, *Fixed —
Colour management*):

1. log DPX / Cineon reach OCIO as code values when their input space is an encoding;
2. EXRs default to `scene_linear` with the built-in configs (their `.exr` → ACES2065-1 rule
   is skipped);
3. one input colour space order for every format (own → board rule → config file rule →
   board default → format default);
4. a look goes on top of the view's own looks instead of replacing them.

This page keeps the rest, with what each would take. Roughly in order of value.

## HDR displays and the monitor

**Problem.** The board is drawn as 8-bit SDR, but the display menu offers every display the
config has: with the built-in config that includes *Rec.2100-PQ*, *Display P3 HDR* and
*ST2084-P3-D65*. Picking one shows PQ code values on an SDR surface (washed out), with no
warning. Separately, on macOS Qt surfaces are sRGB-tagged and the OS converts to the panel,
so choosing *Display P3 - Display* there converts twice.

**Options.**
- Mark HDR displays in the menu (or hide them behind a *Show HDR displays* switch) and say
  in the panel that the board is SDR. OCIO 2.3+ can't tell HDR from a display's name alone;
  use the display colour space's encoding (`ColorSpace.getEncoding()`: `hdr-video`) and
  fall back to the name.
- Tell people the OS handles their monitor: *sRGB - Display* is right on almost every
  desktop. A one-line hint under *Display* when it isn't sRGB.
- Real HDR output (an FP16 / scRGB swapchain) is a much bigger job, and only worth it if
  reviewing HDR deliverables on the board becomes a need.

## Exposure in scene-linear, through OCIO

**Problem.** Exposure multiplies the pixels in their input colour space before the view
(`exr/decode.py`, `view_transform`). Correct for linear input, wrong for an EXR tagged with
a log space. (Film frames read as code values are already converted to scene-linear first,
so they are fine.)

**Fix.** An `ExposureContrastTransform` (style linear) in the `scene_linear` role, between
the input and the view, like OCIO's own viewers. Make exposure (and the viewer gamma) a
*dynamic property* of the processor: scrubbing then needs no new processor and no new key,
which is also a speed-up.

## One LUT engine

**Problem.** The *LUT (.cube)* effect uses `ocio/cube.py` (numpy, trilinear); a board or
image LUT uses OCIO's `FileTransform` (`INTERP_BEST`, tetrahedral). The same `.cube` looks
slightly different in the two places. `cube.py` also ignores `LUT_IN_VIDEO_RANGE` and
rejects Resolve's 1D shaper + 3D cubes.

**Fix.** Apply the effect through OCIO when it is installed (keep `cube.py` as the fallback
without it), with tetrahedral interpolation. Then the two paths agree and every LUT format
OCIO reads works in the effect too.

## Smaller ones

- **Luma coefficients.** The *Luminance* channel uses the config's default luma
  coefficients, which describe its reference space, on pixels still in their input space.
  The built-in config also reports Rec.709 coefficients for an ACEScg working space.
  Compute luma in `scene_linear` from that space's primaries (OCIO can give a matrix to
  CIE XYZ: take its Y row).
- **Wide-gamut ICC profiles.** A scene image whose embedded profile isn't in
  `PROFILE_SPACES` is converted by Qt to sRGB before OCIO, so out-of-sRGB colours are
  clipped first. Convert to a linear wide space (linear Rec.2020) instead, as float.
- **16-bit through a baked 3D LUT.** 8/16-bit images go through a 65³ LUT sampled over
  0…1. That's within about a quarter of an 8-bit level for encoded input (sRGB, log), but
  measured 337 16-bit levels (about 1.3 8-bit levels) in the shadows for *linear* input.
  Use a shaper (OCIO's `Baker` supports one), or skip the bake for linear input.
- **Banding.** The EXR path quantises to 8 bits without dither; dark gradients through
  ACES 2.0 band. Add a tiny ordered dither before quantising, or keep 16 bits.
- **Video-range DPX.** 10-bit video DPX is usually legal range (64–940); it is read as
  full range. Read the header's reference low/high code values and scale.
- **Downscaled film frames.** Film frames read as code values are converted to linear
  before the box filter, so levels are averaged in linear light, at the cost of one
  full-resolution OCIO pass per file. If that ever shows in profiles, convert per level
  instead (cheaper, but averages log values at zoomed-out levels).
- **Display images through *Instead of view* LUTs.** A display image with a replace-view LUT
  is converted from display-referred sRGB into the LUT's (usually scene-referred, log)
  space, which goes through the config's default view transform backwards. Legal OCIO,
  rarely what anyone wants: consider refusing that combination with a note.
