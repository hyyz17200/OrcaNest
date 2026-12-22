<img src="docs/images/icon.png" width="88" align="left" alt="">

# OrcaNest

**Fit more parts on every plate.** True-shape nesting for OrcaSlicer.

[简体中文](README.zh-CN.md)

![The same bracket and bed: 12 parts with OrcaSlicer fill bed, 24 with OrcaNest](docs/images/compare.png)

*69 mm bracket, 250 × 250 mm bed, 2 mm spacing, 40 s search. Repeat runs gave 23–24 parts.*

## Why

OrcaSlicer's arrange treats each part as its convex hull. The empty space inside an L, a U or a ring is wasted.

OrcaNest uses the real outline, so concave parts interlock. The closer a part is to a solid rectangle, the smaller the gain.

## What it does

- **Nests real outlines**, including concave edges and holes, at any rotation.
- **Fills the plate with complete kits.** Ask for 1 bracket + 2 clips and you get matching quantities.
- **Makes room for brim and supports.** It can slice the plate once and measure how far they really reach.
- **Checks the result** against the original geometry before anything is applied.
- **Works in your open project.** Apply, slice, or undo the whole layout with one click.

![The OrcaNest window with a nested kit of brackets and clips](docs/images/window.png)

## Install

You need an **OrcaSlicer nightly build (2.6.0-dev)**. Stable 2.5.x lacks the plugin API that OrcaNest uses.

1. In OrcaSlicer, open **Plugins → Install plugin** and browse **Orca Cloud** (recommended).
2. Find **OrcaNest** and install it. Orca downloads the Python packages it needs and asks you to allow them.

To install by hand, download the `.whl` from [Releases](https://github.com/hyyz17200/OrcaNest/releases) and choose **Install local plugin**.

## Use

1. Put one of each part on the plate, or as many as one kit needs.
2. Press **Space** on the plate, type `OrcaNest`, press Enter.
3. Check the quantity per set and click **Optimize**. Stop whenever the result is good enough.
4. Click **Apply to project** or **Apply and slice**.

If you print with brim or supports, click **Measure by slicing** before you optimize.

## Good to know

- **"Too close to others" after applying:** Orca checks spacing with convex hulls, so it says this about any interlocked layout. A real collision is reported after slicing as a G-code path conflict.
- **Print by layer.** By-object printing needs clearance for the toolhead, which dense nesting removes.
- The search is time-limited. It finds good layouts, not provably optimal ones.
- Tested on Windows only. The window is in English or Simplified Chinese.

## How it works

1. Project each part's mesh onto the bed and take its true outline.
2. Expand it by the reserve you set, then simplify it for the solver.
3. Search for dense layouts with [PackingSolver](https://github.com/fontanf/packingsolver).
4. Measure the gaps again on the original outlines and drop any part that fails.
5. Write positions and rotations back to the project, then read them back to confirm.

More detail is in the [user guide (Chinese)](docs/guide.zh-CN.md).

## Development

```
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pip wheel . --no-deps -w dist
```

`python -m orcanest project.3mf` nests a saved 3MF from the command line.

## License

[GPLv3](LICENSE). Bundles CPython's `python3.dll` under the [PSF license](orcanest/_dll/LICENSE-PYTHON.txt). Uses PackingSolver (MIT), Shapely (BSD) and NumPy (BSD).
