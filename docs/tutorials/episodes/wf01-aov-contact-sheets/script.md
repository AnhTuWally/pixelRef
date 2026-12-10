# Workflow Guide 01: Asset Look Dev Contact Sheet

> Target length: ~4 minutes · 15 upbeat atomic beats · Format: Storyboard GIF Site → Automated 1080p Video

---

## b01_intro_card
> [On screen: Title slate — Asset Look Dev Contact Sheet]

Hey there! Want crisp, colour-managed Look Dev Contact Sheets in
seconds? Let's build one reusable template, add a Macbeth chart and
AOV passes, and batch-render multiple EXRs!

---

## b02_search_render_area
> [On screen: Blank board (right panels tucked) -> Right-click search "render" -> click Render Area -> drag frame & resize]

Let's jump straight onto a blank canvas! Right-click anywhere, type
"render", and click Render Area. Now drag across your board to draw a
frame — a Render Area is your magic export window, so anything inside
exports at an exact pixel size!

---

## b03_config_title_preset
> [On screen: Attribute Editor soloed -> double-click orange tab to name Lookdev_AOV_Sheet -> Preset Square 2048 -> HD 1920x1080]

Click the Render Area to pop open its settings in the Attribute Editor,
and double-click the orange tab to name your export! Under Render, you
can pick a preset like Square or HD 1920 by 1080, or type in custom
pixel dimensions.

---

## b04_config_orient_bg
> [On screen: Attribute Editor -> flip Orientation Vertical / Horizontal -> toggle Transparent -> dark slate Background]

Love switching layouts? Flip Orientation between Vertical and Horizontal
with a single click! And down in Attributes, toggle Transparent for crisp
alpha exports, or pick a clean dark slate Background so your lookdev
really shines!

---

## b05_simple_drop_title
> [On screen: Right panels tucked -> drag copper_v003 EXR onto left hero slot + type review header inside Lookdev_AOV_Sheet]

Awesome! Now let's tuck those side panels away and build a simple
contact sheet inside! Drag our lathed copper orb EXR into the left half
of the frame, then type a clean review header at the top — they join
your Render Area automatically!

---

## b06_simple_make_template
> [On screen: Right panels tucked -> real right-click context menu inside Render Area -> "Make Template" -> untick static elements & name Asset + Beauty -> purple dashed outlines]

Here's the best part — turn it into a reusable template! Right-click
inside the Render Area, pick Make Template, untick the elements you
want to keep static, name your Asset and Beauty slots, and confirm!
Those purple dashed outlines mean your sheet is officially ready to
reuse!

---

## b07_simple_fill_template
> [On screen: Right panels tucked -> real right-click context menu on canvas -> "Fill Template" -> type Jade Orb -> drag orb_jade_v002.exr into Beauty well]

Let's test it right away! Right-click the canvas and open Fill
Template. Type a fresh Jade Orb title into Asset, then drop
orb_jade_v002 dot exr onto the Beauty well — boom, your sheet swaps live
without shifting a single pixel!

---

## b08_add_macbeth
> [On screen: Right panels tucked -> drag macbeth_chart.png below Beauty + highlight to compare with 3D chart in EXR]

Now let's supercharge that exact same sheet for full studio lookdev!
Drag our 24-patch Macbeth ColorChecker chart right below Beauty so
supervisors can compare it side by side with the 3D chart inside every
EXR!

---

## b09_board_ocio
> [On screen: Click empty canvas -> Attribute Editor Canvas Colour -> EXR view OCIO, ACEScg to ACES 2.0, tick Save with this board]

Click empty canvas for Canvas Colour! Set EXR view to OCIO, choose
ACEScg into ACES 2.0, and tick Save with this board — so every render
looks rock-solid and matches your studio pipeline!

---

## b10_pick_aov_passes
> [On screen: Duplicate & resize EXR into four tiles on the right -> press Tab to open Attribute Editor -> open EXR View Layer dropdown live to pick diffuse, specular, normal -> open Input dropdown on normal for Utility / Raw]

Now let's duplicate the EXR into four tiles on the right, press Tab
to open the Attribute Editor, and pick each render pass right in EXR
View! Open Layer and switch the first tile to diffuse, and the next
to specular — both keep Auto ACEScg. Then pick the normal layer, and
open Input to lock Normal to Utility Raw so vectors never tone-map!

---

## b11_zdepth_exposure
> [On screen: Select Z-Depth tile -> EXR View Layer -> Z -> Input -> Utility / Raw -> adjust Exposure in EXR View to -2.5 EV]

For the Z-Depth tile, pick the Z layer in EXR View and switch Input to
Utility Raw too! Since linear depth starts bright white at zero stops,
dial Exposure down to minus 2.5 right here in the Attribute Editor until
the foreground and background depth gradient pops cleanly!

---

## b12_update_template
> [On screen: Right panels tucked -> real right-click context menu on border -> "Edit Template" -> tour 5 ticked AOV slots & unticked Macbeth chart]

Time to lock it all in! Right-click the frame, choose Edit Template, and
keep all five AOV slots ticked — Beauty, Diffuse, Specular, Normal, and
Depth — while leaving the Macbeth chart and labels unticked so they stay
anchored forever!

---

## b13_fill_all_aovs
> [On screen: Right panels tucked -> real right-click context menu on canvas -> "Fill Template" -> type Jade Orb v002 + drop orb_jade_v002.exr into all 5 wells -> zoom fluted passes]

Let's see the whole five-pass sheet in action! Right-click, open Fill
Template, update Asset to Jade Orb version two, and drop
orb_jade_v002 dot exr into all five wells. Every pass keeps its exact
layer, Raw lock, and exposure — look how vividly those fluted normals
and depth pop!

---

## b14_batch_multi_exr
> [On screen: Right panels tucked -> real right-click context menu -> "Batch Export" -> spot-check Copper, Jade, Obsidian live + output pattern + Export All & CLI toast]

And for the finale — batch magic! Right-click and open Batch Export to
load a JSON or CSV list of EXRs. Spot-check Copper, Jade, and Obsidian
live on your board, set your output naming pattern, and hit Export All —
or fire the CLI for instant colour-managed sheets!

---

## b15_outro_card
> [On screen: Cute pastel outro card — "Happy Lookdeving!" & "let your creativity shine"]

And that's a wrap! One reusable template for crisp, colour-managed
lookdev contact sheets in seconds. Grab the starter pack below, drop in
your own EXRs — happy lookdeving, and let your creativity shine!
