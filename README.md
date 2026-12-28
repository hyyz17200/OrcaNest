<img src="docs/images/icon.png" width="88" align="left" alt="">

# OrcaNest

**True-shape nesting for OrcaSlicer.** OrcaNest arranges parts by their real outline, so concave parts interlock.

[简体中文](README.zh-CN.md)

![The same bracket and bed: 12 parts with OrcaSlicer fill bed, 24 with OrcaNest](docs/images/compare.png)

*69 mm bracket, 250 × 250 mm bed, 2 mm spacing, 3 mm margin, 40 s search. OrcaNest 0.10.0 placed 24 parts in each of 8 runs.*

## Why

OrcaSlicer's arrange treats each part as its convex hull. The empty space inside an L, a U or a ring is wasted.

OrcaNest uses the real outline, so concave parts interlock. The closer a part is to a solid rectangle, the smaller the gain.

## What it does

- **Nests real outlines**, including concave edges and holes, at any rotation.
- **Fills the plate with complete kits.** Ask for 1 bracket + 2 clips and you get matching quantities.
- **Fills the gaps in your own layout.** Keep what is on the plate as it is, and add more parts in the free space.
- **Keeps clear of real supports.** It slices in the background to get their shape, so a branch on one side only takes space on that side.
- **Groups small batches in the middle.** Set a limit, and the parts are pulled together in the centre of the bed. Time left over goes into a larger margin to the edge of the bed.
- **Knows the limits of your printer.** It keeps clear of the prime tower and of areas that Orca excludes, leaves room for the skirt, and stays where the nozzle can reach.
- **Checks every layout** against the original geometry before you see it.
- **Keeps the best layout.** Stop at any time and continue later. If your current arrangement fits the settings, it is only replaced by one with more parts or, once your limit is reached, by one with a margin more than 0.1 mm larger.
- **Works in your open project.** Apply, slice, or undo the whole layout with one click.

![The OrcaNest window with a nested kit of brackets and clips. Supports are translucent](docs/images/window.png)

## Install

You need **OrcaSlicer 2.6 or later**, which is currently a nightly build. Stable 2.5.x lacks the plugin API that OrcaNest uses.

1. In OrcaSlicer, open **File → Plugins** and click **Install plugin**. This opens Orca Cloud.
2. Find [**OrcaNest**](https://cloud.orcaslicer.com/p/437a89bf0eab) and install it. Orca downloads the Python packages it needs and asks you to allow them.
3. When the plugin first loads, allow it to run `orca-slicer`. It slices in the background to find the supports. Choosing No disables the plugin.

To install by hand, download the `.whl` from [Releases](https://github.com/hyyz17200/OrcaNest/releases) and choose **Install local plugin** from the menu of the same button.

## Use

1. Put one of each part on the plate, or as many as one kit needs.
2. Press **Space** on the plate, type `OrcaNest`, press Enter.
3. Check the quantity per set and click **Optimize**. Stop whenever the result is good enough, or click **Continue** to add more search time.
4. Click **Apply** or **Apply and slice**.

With supports, **Optimize** first pauses Orca for a few seconds to export a copy of the project, then slices it in the background. That usually takes less than a minute. The support outlines are kept until you quit Orca, so changing quantities or spacing does not slice again. Parts with painted support or variable layer height are sliced again each time you open the window.

While it runs, the window shows the count next to the original one, such as **30 parts (was 18)**, and how long ago the last better layout was found. The [user guide](docs/guide.md) explains the rest.

## Good to know

- **"Too close to others" after applying:** Orca checks spacing with convex hulls, so it says this about any interlocked layout. A real collision is reported after slicing as a G-code path conflict.
- **Parts with supports turn in 90° steps**, because supports change with the rotation. To place a long part diagonally, turn it by 45° in Orca before you open OrcaNest.
- **No extra room is kept for ordinary brims.** Orca joins or trims brims that meet. To keep them apart, tick **Extra room per part** under **Advanced**, then click **Room for brims** or type a distance.
- **Print by layer.** By-object printing needs clearance for the toolhead, which dense nesting removes.
- The search is time-limited. It finds good layouts, not provably optimal ones.
- Tested on Windows only. Printers with two nozzles are only checked by slicing in Orca. The window is in English or Simplified Chinese.

## How it works

1. Project each part's mesh onto the bed and take its true outline. For parts with supports, slice a copy of the project in the background and add the supports to the outline.
2. Expand it by the extra room you set, then simplify it for the solver.
3. Search for dense layouts with [PackingSolver](https://github.com/fontanf/packingsolver).
4. Measure the gaps of each better layout again on the original outlines, and drop any part that fails.
5. Write positions and rotations back to the project, then read them back to confirm.

More detail is in the [user guide](docs/guide.md). What is new is in the [changelog](CHANGELOG.md).

## Development

```
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pip wheel . --no-deps -w dist
.venv\Scripts\python tools/check_wheel.py dist/orcanest-0.11.0-py3-none-any.whl
```

`python -m orcanest project.3mf` nests a saved 3MF from the command line.

## Special thanks

To [bloodf](https://github.com/bloodf), author of [**Organizer**](https://cloud.orcaslicer.com/p/5bf381fd42d4). Its clean window and the way it centers small batches inspired OrcaNest 0.7.0. Organizer also nests by real outlines, runs on OrcaSlicer 2.5 and supports by-object printing, so check it out too.

## License

[GPLv3](LICENSE). Bundles CPython's `python3.dll` under the [PSF license](orcanest/_dll/LICENSE-PYTHON.txt). Uses PackingSolver (MIT), Shapely (BSD) and NumPy (BSD).
