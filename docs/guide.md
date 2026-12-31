# OrcaNest user guide

[简体中文](guide.zh-CN.md)

For installation and a quick start, see the [README](../README.md). What is new in each version is in the [changelog](../CHANGELOG.md).

## Use

1. Open the plate, set up orientation, material and print settings, then open OrcaNest. There is no need to select a model or save the project first. Orca's main window takes no input while the OrcaNest window is open.
2. **Check the parts.** All copies of an object share one row, with the first copy on the plate as the template. The parts that make up an object move together. **Per set** starts with the simplest ratio of what is on the plate, and is hidden when there is only one kind of part. The box in front of a name has the colour that the part has in the preview.
   - Parts you untick stay where they are, and the layout goes around them. To keep all parts and only add more, see [Keep the current layout](#keep-the-current-layout).
   - Greyed-out parts cannot be arranged. The copies on this plate must be printable, and all copies must have the same scale and mirroring.
   - Parts with a **support** tag [keep clear of their supports](#supports).
3. **Click Optimize.** OrcaNest checks candidates on the original outlines before display and keeps only complete sets. Running previews and logs update at most once a second; stopping, completion and errors appear immediately. You can stop at any time. The search is time-limited and does not guarantee the best possible layout.
4. **Click Apply or Apply and slice.** The one you used last is highlighted. OrcaNest makes sure that the project has not changed, then writes each position and reads it back. It never saves the project. Check the result in Orca and save it yourself.
5. **Undo the whole layout.** After applying, Orca shows a notification in the lower right corner. **Undo layout** takes you back to the state before, in about 11 s for 60 parts. The notification disappears after about five minutes, or stays if slicing gave warnings. If you have moved parts or changed quantities since, OrcaNest refuses, so that your own changes are not lost.

**Continue** adds the currently selected **Longest search** budget. It retains the best qualified preview and adds active search time, excluding pauses and waiting. The right side shows only this round, such as **21/60 s**. Below the count, **Last find 5 min ago** measures active time since the qualified part or complete-set count increased; equal counts do not restart it. It says **just now** for the first 10 seconds, then counts in steps of 10 seconds and from one minute on in whole minutes. Before a first result it says **Finding a layout…**; an unchanged qualified seed says **Nothing better yet**. Changing only the duration keeps the result usable. Changing constraints switches the button to **Optimize again**. If the model, plate or printer changed, reopen the window to read it again.

The main line shows the qualified count and a smaller original count: **30 parts (was 18)**. Kits show only complete sets here. Hover for total parts, net quantity change and percentage; a zero or unqualified baseline has no improvement percentage. The tooltip and the log also say if the original plate does not fit the current settings. Filling gaps emphasizes additions and dims the retained layout-object count. Continuing keeps the first baseline. If you close without applying, a result can be restored while the project is unchanged; painted supports and variable layer height are exceptions.

Retained layouts use layout-object counts, without estimating bodies inside an assembly. Their percentage is explicitly labelled as growth by layout-object count. When constraints change, a previous preview is only a private proposal until it passes the new exact checks. An unchanged modal window keeps its project identity. What is kept of the outlines is described under [Supports](#supports).

Before normal searching, OrcaNest checks all selected parts against each other, the bed and every fixed obstacle, including support directions, quantity limits, kit ratios and safe instance counts across plates. Gaps or edge problems between unselected fixed objects get a separate warning, with the same words during the search and after it; they do not disqualify a selected arrangement that passes the same checks as a new result. Qualification then covers the selected parts, not the whole plate. Filling gaps retains its existing scope and rules. A qualified arrangement provides a fallback and wins ties during the count search. The search briefly tries larger freely rearranged counts, then returns to independent search within the same budget. Every new solver improvement still passes the existing exact checks.

When the search ends, the line below the count says **Done** or **Stopped**, followed by the smallest margin if OrcaNest tried to increase it. Hover over it for the smallest spacing and margin of the parts placed in this round. If the number shown or the total number of parts is lower than before, the original count is orange, neither application button is highlighted, and Enter does not press them. A click still works, without a further question. If only single objects lose copies, a short line names them, such as **clip: 18 → 10**. Count, state and errors stay in view; the settings above scroll if there is little room, and very long details scroll on their own. An error also says what you can do, if OrcaNest knows. If a continuation fails or is stopped, the best layout is checked again and kept. It can be applied as long as nothing else has changed.

If copies of a selected model rest on different faces or at different heights, a warning names the objects before you apply: all copies get the face and the height of the first one. This is only a warning. Ordinary rotations around Z, unticked objects and objects kept in place do not trigger it.

**Apply and slice** adds the print time and the filament weight to the notification. If Orca reports warnings or slicing fails, the notification says so. The layout stays and can still be undone. Orca's "too close to others" message compares convex hulls and appears for every interlocked layout, so it does not count as a warning.

### Settings

| Setting | Meaning | Default |
|---|---|---|
| Spacing | Smallest distance between parts | 2 mm |
| Margin | Smallest distance from a part to the edge of the bed | 3 mm |
| Rotate | Allowed angles, starting from the template's current direction | Free |
| Limit | Most parts or sets to place. Leave it empty to fill the plate | None |
| Advanced → Longest search | Each start or continuation adds this budget. Margin search continues until time runs out, you press **Stop**, or geometry rules out a better result. | 120 s |
| Advanced → Keep the current layout, only fill the gaps | [Moves nothing](#keep-the-current-layout) and adds more parts around what is there | Off |

**Rotate** offers Free, 45° steps, 90° steps, 0° / 180° and Off. Supports change with the angle, and each direction has to be sliced on its own. Parts with supports therefore only turn in multiples of 90°. To keep them as they are, tick **Do not rotate parts with support** under **Advanced**. To place a long part diagonally, turn it by 45° in Orca before you open OrcaNest.

A short hint next to **Rotate** follows the selected supported objects and their actual rotation restrictions. It is hidden when no selected object has a support restriction.

**Skirt.** Orca does not print a plate whose skirt leaves the bed. If the margin is too small for the skirt and for outer brims, which lie inside it, OrcaNest uses a larger margin and says so in the log and the tooltip of the result.

**Small batches.** OrcaNest finishes the count search, centring and exact checks first. Once it reaches your limit in parts or complete sets, it uses any time left to increase the smallest distance to the outer edge of the bed. If the original plate already meets the requested quantity and passes all checks, a new layout must improve its minimum margin by more than 0.1 mm to replace it. Set proportions, spacing and clearances stay the same. Fixed parts, prime towers and excluded areas limit movement.

The status line below the count shows the minimum margin and, when space allows, seconds since the last visible gain. It shows the actual minimum margin at the end. This distance to the outer bed edge accounts for each part’s extra clearance and the support outline at its chosen angle. Nozzle reach is checked separately. **Stop** keeps the best checked preview. **Continue** resumes from it and the last search position with unchanged settings. Only **Apply** changes the plate. This extra search is skipped if the limit is blank or has not been reached, or when filling gaps.

### Keep the current layout

Tick **Keep the current layout, only fill the gaps** under **Advanced** if you placed parts by hand and only want more of them in the free space.

- **All parts on the plate stay** exactly as they are, ticked or not. The new ones keep clear of their real outlines, supports and extra room.
- **The ticks say which parts to add.** If the plate has several kinds of parts, the option clears all ticks so that you can choose, and starts with one of each per set. When you turn it off, your earlier ticks and numbers come back.
- **Limit** and **Per set** only count the added parts.
- **Parts that are already too close** to each other or to the edge get the usual red marks. They do not stop the search and are not moved. New parts keep the full spacing and margin, to these parts as well.
- **The result** highlights the added parts or complete kits and lists the retained baseline separately. A compound object is counted as a retained layout object; OrcaNest does not guess how many pieces it contains. If retained parts fail current constraints, qualification refers only to the new parts. **Apply** only adds copies, and **Undo layout** removes them again. The smallest gap includes the one between added and kept parts.
- **All copies of the part must be printable**, also those on other plates. Otherwise Orca adds none, and OrcaNest says so before the search.
- The option is off again the next time you open the window.

Limits:

- An object that consists of many internal parts is a single row and moves as one. If your whole layout is one such object, split it in Orca first, or put a separate single part beside it and tick only that.
- Added parts do not use holes inside kept parts.
- Orca adds no copies of a cut object that is still linked to its other pieces, such as one cut with connectors. OrcaNest says so before the search.
- With more than 50 kept parts, those that lie close together count as one area. New parts then do not reach into narrow gaps between them with a thin end.
- With several dozen kept parts, every step of the search takes longer. A short limit may then add few parts or none although there is room, so leave **Longest search** at 120 s.

### Window

- Drag the divider between the list and the preview to change the width. Double-click it to go back to automatic, which follows the length of the part names.
- The taller the window, the more rows the list shows.
- OrcaNest remembers the size of the window, the width of the list, whether **Advanced** and **Log** are open, and the settings. Whether to keep clear of the prime tower is decided anew for each plate, and **Keep the current layout** always starts off.
- Red marks in the preview show where parts on the current plate overlap, leave the bed or are too close. They appear before you optimize, up to 150 of them.

### Supports

Parts with supports, enforced support layers or a raft have a **support** tag next to their name. When you click **Optimize**, OrcaNest does this:

1. **Export a copy of the project.** Orca pauses for a few seconds, or about 10 s for large models. The copy includes unsaved changes. Your project stays as it is.
2. **Slice it in the background** with your own OrcaSlicer, to get the outline of the supports in each direction. Five kinds of parts in 16 directions take about 20 s, a model with 1.93 million faces in 4 directions about 45 s. This does not use up search time. If free memory is short, OrcaNest slices fewer directions at a time, which takes longer.
3. **Search.** In the preview, solid colours are the model and translucent areas are its supports. Each copy is checked with the real outline for its own angle.

Good to know:

- **Support outlines stay in memory** until you quit Orca, also for the next window. Changing quantities or spacing and continuing do not slice again, and of new directions only the missing ones are sliced. After a change of the model, its tilt or its support settings, the part is sliced again. Parts with painted support or variable layer height are the exception: plugins cannot see these contents, so their support outlines only last as long as the window. Nothing is saved to disk.
- **The outlines of the parts themselves** are kept separately, also until you quit Orca. A model is projected once for all its copies, even if they are moved or turned around Z, and painted support or variable layer height make no difference here. A change of the mesh, tilt, scale or mirroring leads to a new projection.
- **Parts that stay in place** are avoided together with their supports.
- **Directions that do not fit on the bed** are left out. The log and the tooltip of the result say so.
- **If reading the supports fails**, OrcaNest names the part and the angle. It never treats this as "no support". You can untick **Keep clear of supports** under **Advanced** to use only the model outlines and the extra room you entered.
- The red marks before optimizing do not include supports.

### Timing and diagnostics

Each finished round adds one localized timing summary, with preparation, support extraction when needed, solving and exact checks. Detailed measurements stay in the local `orcanest.timing` debug logger and the session's last 20 debug records: native project reads, export, preparation, support cache hits and slices, solver setup, solving, first and best qualified-result milestones, validation, preview generation, finalization and application when those stages ran. The page also keeps its drawing counters in `debugTimings`. No timing file is written automatically.

**Log** shows few lines for each round: first the version of OrcaNest and the longest search, then notes and warnings, errors in full, and at the end the result with the times. Everything that the window warns about is in there as well. A warning that the solver repeats appears once, followed by how often it came. If layouts were found but none passed the exact check, one line says so. Single attempts, support areas and coordinates are not shown and not kept in a file; the command line prints the attempts with `-v`. No check is left out.

After slicing, the status changes to preparation, waiting for an earlier round to finish, or final checks as those stages actually begin. Each stage shows its own elapsed seconds, refreshed once per second. Waiting does not count as active search time; a measured wait of at least 0.1 seconds joins the same round summary instead of adding another log line.

Durations use measured intervals; milestones are timestamps relative to the request, not additional durations. Exact candidate checks are subtracted from solver wall time in the stage summary. Active search time includes those checks and any final solver compaction, but excludes support extraction and pauses. Read measurements can precede the request stopwatch. The debug record does not sum these overlapping concepts into a fictitious total. Drawing a candidate less often does not reduce candidate validation.

### Brims and extra room

**Ordinary brims get no room of their own.** Orca merges or trims brims that meet, and cuts off what would leave the bed. Adhesion may be weaker there.

To give certain parts more room, or to keep brims apart, tick **Extra room per part** under **Advanced**. The list then has a **Room (mm)** column. Enter a distance from 0 to 50 mm, which is kept on every side. It applies to all copies in the row, and starts at the outer edge of the supports if there are any. Parts that stay in place can have extra room too. Unticking the option clears all values.

The smallest distance between two parts is the room of both plus the spacing. With 2 mm spacing and 3 mm margin:

| Case | Smallest distance |
|---|---|
| Bracket with 5 mm room, clip with none | 5 + 0 + 2 = 7 mm |
| Two brackets with 5 mm room each | 5 + 5 + 2 = 12 mm |
| Bracket to the edge of the bed | 5 + 3 = 8 mm |
| Bracket to an excluded area or the prime tower | 5 + 2 = 7 mm |

**Room for brims** reads the brim settings of each part and raises its room to the brim width plus the gap. Larger values stay. A 5 mm brim with a 0.1 mm gap gives 5.1 mm. This only covers outer brims, with or without an inner one, and skips parts whose brim size is unknown or out of range. If the base of a part is smaller than its projection, the value is larger than necessary.

The preview shows the extra room as a translucent border. The gaps and margins in the result are measured without it, and only for the parts of this layout.

**OrcaNest remembers the values** for the project, plate and part. In saved projects, it recognises parts by path, plate number, name and geometry, and keeps up to 1000 entries above zero. Unsaved projects, and separate objects with the same name and shape on one plate, are only told apart until you quit Orca. The values stay valid when you move a part, turn it around Z or change its quantity. After a change of tilt, scale or mirroring, check the values with an orange border. The values are stored in the plugin's settings, not in the 3MF, and never change the model.

If you entered extra room for a part with supports while **Keep clear of supports** was off, it may have been meant for the supports. When you turn the option on again, choose **Clear** or **Keep both** before you optimize.

### Filament shrinkage

If the filament has a shrinkage value such as 99.5%, Orca enlarges the parts before printing. OrcaNest works with the enlarged size. If the filaments on a plate have different values, Orca does not compensate, and OrcaNest uses the original size as well.

### Printers with two nozzles

On the Bambu Lab H2D, H2C and X2D, most of the bed can be reached by both nozzles, and a strip along the edge only by one of them. OrcaNest picks the area by the filament grouping of the plate:

| Filament grouping | Area for the parts |
|---|---|
| Filament-Saving Mode with a single filament | What the main nozzle reaches. This is the right one on the H2D and H2C, and the left one on the X2D |
| Custom Mode | What the nozzle you chose reaches, or the area shared by both if you use both |
| Anything else | The area shared by both nozzles |

Parts are centred on the middle of the bed, which both nozzles reach. Only a very full plate moves to one side and uses the strip of the main nozzle. A note below the result then says which nozzle reaches all parts. If your filament is on the other one, first choose the nozzle with Custom Mode in Orca, then optimize again.

### Examples for sets

| On the plate | Per set when the window opens | Example result |
|---|---|---|
| 1 base | 1 part | 37 parts |
| 1 base, 2 clips | base 1, clip 2 | 12 sets · 36 parts |
| 12 bases, 24 clips | base 1, clip 2 | 12 sets · 36 parts |

OrcaNest works out the ratio once, when the window opens. After that, your own changes count. If the numbers on the plate do not form a useful ratio, click **One of each** to start over.

**Log**, below **Advanced**, shows the main steps, warnings and errors of the search. **Optimize** clears it, **Continue** adds to it.

## Command line (one kind of part only)

```
python -m orcanest project.3mf [--object ID] [--max 60] [--spacing 2] [--margin 3] [--time 120]
                    [--rotation-step 0] [--bed 256x256] [-o output.3mf] [--svg preview.svg] [-v]
python -m orcanest project.3mf --list      # list the object IDs
```

## How it works

| Module | What it does |
|---|---|
| `orca_bridge.py` | Copies meshes and transforms on the UI thread, identifies objects by their stable IDs, and applies, undoes and slices from the Script worker thread |
| `project3mf.py` | Reads Orca and Bambu 3MF files, including the sub-model files of the production extension, component transforms, part types and `printable_area`/`bed_exclude_area`. Writes the copies |
| `supports.py` | Prepares a copy of the project, slices it in the background, reads the outline of the supports in each direction from the G-code, and checks that the toolpaths match the positions of the parts |
| `raster.py` | Draws the support paths on a 0.05 mm grid to find the area that they cover |
| `clearance.py` | Checks the extra room, estimates outer brims and recognises remembered parts |
| `tower.py` / `nozzles.py` | Works out the size and place of the prime tower, and which part of the bed the nozzles in use reach |
| `geometry.py` | Projects the triangles onto the XY plane and merges them, combines the supports of all directions, expands the outlines by the extra room and simplifies them for the solver |
| `nesting.py` | Puts parts that lie askew upright, if they may be turned by any angle. Asks the solver whether a certain number of parts or sets fits on the bed, and goes on to one more until the time is up. Short knapsack and strip searches help out. Only publishes complete sets that pass the exact check. If there is room to spare, it also searches for the smallest layout |
| `pipeline.py` | Runs the steps in order: outlines, search, centring and checks |
| `compact.py` | Pushes parts together along each axis and tries individual half-turns on rectangular beds |
| `tighten.py` | Uses time left at the requested quantity to increase the minimum margin to the outer plate edge |
| `validator.py` | Measures the real distances from the original projections and the supports at the chosen angle. Checks edges, spacing, overlaps and obstacles independently of the solver, and restores complete sets after dropping conflicts |
| `session.py` / `plugin.py` / `ui_page.py` | Orca window, background threads, progress and preview |

When the command line writes a 3MF, it only rebuilds `<build>` in `3D/3dmodel.model`. All other bytes stay as they are, including the `p:UUID`/`p:path` prefixes.
In `model_settings.config`, it updates the `model_instance` entries of plate 1, with new `identify_id` values, and `assemble_item`.
It deletes `plate_N.gcode`, `.md5` and `plate_N.json`, empties `gcode_file` and clears the plate data in `slice_info.config`.
Meshes, scale and orientation (instance matrix = Rz(θ) · original matrix), materials, filaments and process settings are kept.

If you change the search, `python tools/benchmark.py` shows how many parts it places after 1 s, 5 s and at the end in 18 cases. `--source` takes OrcaNest from another folder, so you can compare two versions. Run both on the same computer.

## Known limits

- OrcaNest uses the origin and the prime tower position of the current plate. It avoids other printable objects on the plate, excluded areas of the bed and the clumping detection area if that is enabled. Orca checks the latter against the convex hull of each part, so a part cannot reach around its corner. Unlock a locked plate first. The command line always works on plate 1.
- An object can have copies on several plates. The limit counts for the current plate, while Orca allows 1000 copies per object in total. Orca only removes copies from the end of the object's list. If a later copy lies on another plate or outside all plates, this plate has to keep a certain number. If the limit is below it, OrcaNest says so before the search. If a search finds fewer, the layout stays visible with the reason, but cannot be applied. Raise the limit, or first select the copies on this plate in Orca and use **Set as An Individual Object**. Filling gaps is not affected.
- **Keep clear of prime tower** is decided anew each time the window opens. It is ticked if Orca will print one on this plate. That takes an enabled prime tower and either more than one filament, a smooth timelapse or clumping detection. A mixed filament counts as the ones it consists of. Other plates and unused filament slots do not count. This is estimated from printable models, painting, filament changes and process settings before slicing, so the real use can differ. While the prime tower is enabled, you can change the tick for the current window. The area follows from the number and the order of the filaments, the layer height and the height of the print. It includes the brim and the angle of the tower, and is usually 1 to 4 mm larger than the real tower. On the command line, use `--ignore-prime-tower` to ignore it.
- **Slice after applying**, so that Orca checks the toolpaths. With Arachne walls, Orca widens very thin places to the minimum line width. Gaps can then be up to 0.1 mm smaller than the spacing.
- **The command line knows nothing about supports** and does not read the remembered extra room.
- Printers with two nozzles are only checked by slicing in Orca, not on real hardware.
- Slicing in the background is only tested on Windows. OrcaNest needs permission to run `orca-slicer`. If you choose No, Orca disables the plugin.
- OrcaNest warns about projects that print by object. The toolhead needs clearance there, which a dense layout does not leave. It also warns about spiral vase mode, where Orca prints only one part per plate unless it prints by object.
- After **Stop**, final checks still have to finish. A native solver call may keep running in the background, especially with many fixed obstacles. Late results are ignored. At most three native calls may run across all rounds together; a continuation waits for a slot before its search clock starts if earlier calls still occupy them. Waiting is cancellable and excluded from active search time. The nominal step limit is 20 s, but the native library can overrun it.
- The longer a single step of the search runs, the more memory it takes. OrcaNest limits a step to 20 s, or less if free memory is very short.
- After you apply the layout, Orca itself needs about 200 MB for every copy and million faces. If your model has very many faces and memory is short, right-click it in Orca and reduce them with **Simplify Model** first.
- PackingSolver is an abi3 build and depends on `python3.dll`, while the Python in Orca only comes with `python312.dll`. OrcaNest includes the official CPython 3.12 forwarder `python3.dll` (PSF license) and uses it only if the normal import fails (see `_compat.py`).
