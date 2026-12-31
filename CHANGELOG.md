# Changelog

[简体中文 (up to 0.10.0)](CHANGELOG.zh-CN.md)

## 0.12.0 (2027-01-01)

- After reaching your **Limit** on a rectangular bed, OrcaNest can use remaining search time to close gaps by sliding parts together and trying allowed 180° turns. **Continue** resumes unfinished moves.
- OrcaNest now checks the outline again after each attempt to combine projected triangles. If the first retry still loses a piece, it tries a second grid. If no reliable outline can be built, it stops with an error in the selected language.

## 0.11.0 (2026-12-28)

### Larger margin with a limit

- **Time left over now goes into the margin.** Once the layout reaches your **Limit**, OrcaNest uses the rest of **Longest search** to move the parts further away from the edge of the bed. The number of parts, the sets and the spacing you set stay the same.
- A search with a limit therefore usually takes the full time now. It only ends earlier if a better result is proven to be impossible.
- The line below the count shows the smallest margin, how it has grown and, if there is room, how long ago it last grew.
- **Stop** works at any time and keeps the best layout so far. **Continue** goes on from there and looks for a larger margin.
- If your current arrangement already has the full number and fits the settings, it is only replaced if the margin grows by more than 0.1 mm.
- Without a limit, if the limit is not reached, or if you only fill the gaps, everything works as in 0.10.0.

## 0.10.0 (2026-12-28)

Versions 0.7.1 to 0.9.0 were not released. Everything in them is included here.

### What works differently from 0.7.0

- **Your current arrangement counts.** If it fits the settings, OrcaNest only replaces it with a layout that has more parts. With the same number, nothing moves, not even to the middle of the bed.
- **Continue instead of starting over.** After a search, the button says **Continue** and adds the time under **Longest search** to the best layout, also after you closed the window and opened it again. After a change of parts or settings it says **Optimize again**.
- **Fewer parts than before need a click.** The original count turns orange, no apply button is highlighted, and Enter does not apply.
- **A limit that Orca cannot apply is refused before the search.** This only concerns objects with later copies on another plate or outside all plates.
- **The margin can be larger than you set,** if the skirt would otherwise leave the bed. The log and the tooltip of the result say so.
- **Keep clear of prime tower** is also ticked for a single filament if Orca prints a tower, such as for a smooth timelapse or clumping detection.
- The permissions and the default settings are the same as in 0.7.0.

### More parts per plate

- The search now works on the real bed, with its shape and its excluded areas. In a benchmark of 46 cases with 30 s each, it placed more parts than the old search in 32 cases, the same in 14 and fewer in none. Round beds and kits gain most. With a limit of only a few seconds, some parts can still come out lower than in 0.7.0.
- Parts that lie askew in the project pack as well as straight ones, if **Rotate** is set to **Free**.
- The first layout usually appears within a second after the search starts.

### Keep a layout and fill the gaps

- New option **Keep the current layout, only fill the gaps** under **Advanced**. Nothing on the plate moves. OrcaNest adds copies of the parts you tick around it, and **Undo layout** removes them again.

### Window

- The count shows the original next to it, such as **30 parts (was 18)**. Below it you see how long ago the last better layout was found. Total parts, percentages, smallest spacing and margin are in the tooltip.
- Every layout in the preview has passed the exact check. The final number is no longer lower than the preview.
- **Stop** takes effect at once. The solver can keep the processor busy for a while in the background.
- A layout with fewer copies of single objects names them, such as **clip: 18 → 10**.
- A warning names objects whose copies lie on different faces or at different heights, because all get the pose of the first one.
- A hint next to **Rotate** says how parts with support may turn.
- **Log** is a section of its own. It shows the main steps, the times, and all warnings and errors. OrcaNest remembers whether **Advanced** and **Log** are open.
- Count, errors and buttons stay in view, also with many parts. Warnings are easier to read on light and dark backgrounds.
- Errors say what you can do, if OrcaNest knows.
- A new warning says that Orca prints only one part per plate in spiral vase mode.
- The Chinese window calls the prime tower 擦拭塔, as Orca does.

### Supports

- Parts with supports now work on the P1P, P1S, X1, X1C and X1E, and on other printers with a nozzle offset, such as some by Elegoo, BenFab and CoLiDo. 0.7.0 stopped with an error there.
- Large parts are ready much sooner. Reading the supports of a part 180 mm wide with normal support took about 100 s for each direction, now less than a second. Slicing comes on top.
- A very small change of size, such as from 100 % to 100.004 %, now gives a new support outline.

### Printers and prime tower

- **Prime tower:** OrcaNest keeps clear of its real size, with ribs, brim and angle. It counts the filaments of a mixed filament, and leaves more room for cyclic tool changes or a custom filament order.
- **Bambu Lab H2D, H2C and X2D:** parts stay where the nozzle in use can reach them. A note tells you if only one nozzle reaches all of them. This is checked by slicing in Orca, not on real printers.
- **Skirt:** it no longer leaves the bed on a full plate.
- **Clumping detection:** parts no longer reach around the corner of its area, which Orca refuses to slice.

### Speed and memory

- Copies of the same model are measured once, and the outlines are kept until you quit Orca. The window for a project with 20 copies of one part opened in about 8 s instead of 69 s, and in less than a second the next time.
- The background slice leaves out the infill. If free memory is short, it takes fewer directions at a time, which takes longer but needs less memory.
- The outline of a model with 1.9 million triangles takes 280 MB instead of 840 MB.
- Plates with many parts that stay in place are checked much faster.
- Very long searches no longer fill the memory.

### Fixes

- Some Windows computers asked whether OrcaNest may run `cmd.exe`. That is gone.
- In rare cases a small piece of a part's outline was missing, so parts could overlap there. Every outline is now checked for this.
- New installations only get versions of NumPy, Shapely and PackingSolver that OrcaNest was tested with.

## 0.7.0 (2026-12-24)

First public release.

- Nests parts by their real outline, including concave edges and holes, at any rotation.
- Fills the plate with complete kits.
- Keeps clear of real supports, which it finds by slicing in the background.
- Pulls small batches together in the middle of the bed.
- Checks the layout against the original geometry before it is applied.
- Works in the open project: apply, slice, or undo the whole layout with one click.
