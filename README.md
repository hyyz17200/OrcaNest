<img src="docs/images/icon.png" width="88" align="left" alt="">

# OrcaNest

**True-shape nesting for OrcaSlicer.** OrcaNest arranges parts by their real outline, so concave parts interlock.

[简体中文](README.zh-CN.md)

![The same bracket and bed: 12 parts with OrcaSlicer fill bed, 24 with OrcaNest](docs/images/compare.png)

*69 mm bracket, 250 × 250 mm bed, 2 mm spacing, 40 s search. Repeat runs gave 23–24 parts.*

## Why

OrcaSlicer's arrange treats each part as its convex hull. The empty space inside an L, a U or a ring is wasted.

OrcaNest uses the real outline, so concave parts interlock. The closer a part is to a solid rectangle, the smaller the gain.

## What it does

- **Nests real outlines**, including concave edges and holes, at any rotation.
- **Fills the plate with complete kits.** Ask for 1 bracket + 2 clips and you get matching quantities.
- **Keeps clear of real supports.** It slices in the background to get their shape, so a branch on one side only takes space on that side.
- **Groups small batches in the middle.** Set a limit, and the parts are pulled together in the centre of the bed.
- **Checks the result** against the original geometry before anything is applied.
- **Keeps a qualified layout while searching again.** Stop and continue with another search budget; compare every result with the original plate.
- **Works in your open project.** Apply, slice, or undo the whole layout with one click.

![The OrcaNest window with a nested kit of brackets and clips. Supports are translucent](docs/images/window.png)

## Install

You need **OrcaSlicer 2.6 or later**, which is currently a nightly build. Stable 2.5.x lacks the plugin API that OrcaNest uses.

1. In OrcaSlicer, open **Plugins → Install plugin** and browse **Orca Cloud** (recommended).
2. Find [**OrcaNest**](https://cloud.orcaslicer.com/p/437a89bf0eab) and install it. Orca downloads the Python packages it needs and asks you to allow them.
3. When the plugin first loads, allow it to run `orca-slicer`. It slices in the background to find the supports. Choosing No disables the plugin.

To install by hand, download the `.whl` from [Releases](https://github.com/hyyz17200/OrcaNest/releases) and choose **Install local plugin**.

## Use

1. Put one of each part on the plate, or as many as one kit needs.
2. Press **Space** on the plate, type `OrcaNest`, press Enter.
3. Check the quantity per set and click **Optimize**. Stop whenever the result is good enough, or use **Continue** to add the currently selected search time.
4. Click **Apply** or **Apply and slice**.

With supports, **Optimize** first pauses Orca for a few seconds to export a copy of the project, then slices it in the background. That usually takes less than a minute. The outlines are kept until you quit Orca, so changing quantities or spacing does not slice again.

Progress shows **30 parts (was 18)**, this round's time on the right and **Last find 5 min ago** below. Kits show sets; filling gaps highlights additions and dims the retained layout-object count. Hover for total parts, quantity change and percentages. A reduction marks the original count in orange, with neutral application buttons and no default Enter action; the tooltip identifies losses. Previews update at most once a second. The log keeps key stages, complete warnings and errors, and one final timing summary per round; technical search traces stay in debug records. Support outlines, including painted support and variable layer height, are reused within the same modal window; hidden inputs are regenerated in a new window.

## Good to know

- **"Too close to others" after applying:** Orca checks spacing with convex hulls, so it says this about any interlocked layout. A real collision is reported after slicing as a G-code path conflict.
- **Parts with supports turn in 90° steps**, because supports change with the rotation. To place a long part diagonally, turn it by 45° in Orca before you open OrcaNest.
- **No extra room is kept for ordinary brims.** Orca joins or trims brims that meet. To keep them apart, tick **Extra room per part** under **Advanced**, then click **Room for brims** or type a distance.
- **Print by layer.** By-object printing needs clearance for the toolhead, which dense nesting removes.
- The search is time-limited. It finds good layouts, not provably optimal ones.
- Tested on Windows only. The window is in English or Simplified Chinese.

## How it works

1. Project each part's mesh onto the bed and take its true outline. For parts with supports, slice a copy of the project in the background and add the supports to the outline.
2. Expand it by the extra room you set, then simplify it for the solver.
3. Search for dense layouts with [PackingSolver](https://github.com/fontanf/packingsolver).
4. Measure the gaps again on the original outlines and drop any part that fails.
5. Write positions and rotations back to the project, then read them back to confirm.

More detail is in the [user guide](docs/guide.md).

## Development

```
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pip wheel . --no-deps -w dist
```

`python -m orcanest project.3mf` nests a saved 3MF from the command line.

## Special thanks

To [bloodf](https://github.com/bloodf), author of [**Organizer**](https://cloud.orcaslicer.com/p/5bf381fd42d4). Its clean window and the way it centers small batches inspired OrcaNest 0.7.0. Organizer also nests by real outlines, runs on OrcaSlicer 2.5 and supports by-object printing, so check it out too.

## License

[GPLv3](LICENSE). Bundles CPython's `python3.dll` under the [PSF license](orcanest/_dll/LICENSE-PYTHON.txt). Uses PackingSolver (MIT), Shapely (BSD) and NumPy (BSD).
