"""A stand-in for OrcaSlicer: writes project copies and slices them from the command line."""

import json
import math
import re
import zipfile

import numpy as np
from shapely import affinity
from shapely.geometry import LineString, MultiLineString, Polygon

from orcanest.project3mf import format_transform, parse_transform

ROOT = """<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:p="urn:p">
 <resources/>
 <build p:UUID="2c7c17d8-22b5-4d84-8835-1976022ea369">
{}
 </build>
</model>
"""


def export(path, objects, settings=None, plates=2):
    """What Orca writes: ``objects`` holds (name, world matrices) in the project's order."""
    items, config = [], ["<config>"]
    for n, (name, matrices) in enumerate(objects):
        items += [f'  <item objectid="{2 * n + 2}" p:UUID="x" transform="{format_transform(m)}" printable="1"/>'
                  for m in matrices]
        config.append(f'<object id="{2 * n + 2}"><metadata key="name" value="{name}"/><metadata key="brim_type" value="outer_only"/><metadata key="sparse_infill_density" value="40%"/>'
                      f'<metadata key="support_type" value="tree(auto)"/><part id="1" subtype="normal_part"/></object>')
    for n in range(plates):
        config.append(f'<plate><metadata key="plater_id" value="{n + 1}"/><metadata key="print_sequence" value="by object"/>'
                      '<model_instance><metadata key="object_id" value="2"/></model_instance></plate>')
    config.append('<assemble><assemble_item object_id="2"/></assemble></config>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("3D/3dmodel.model", ROOT.format("\n".join(items)))
        z.writestr("3D/Objects/mesh.model", "a mesh")
        z.writestr("Metadata/model_settings.config", "\n".join(config))
        z.writestr("Metadata/brim_ear_points.txt", "2 1")
        z.writestr("Metadata/project_settings.config", json.dumps(
            {"brim_type": "auto_brim", "enable_support": "1", "independent_support_layer_height": "1", "sparse_infill_density": "15%",
             "different_settings_to_system": ["enable_support", "", ""], "post_process": ["upload.exe"], **(settings or {})}))


BAMBU = dict(feature="; FEATURE: ", width="; LINE_WIDTH: ", start="; printing object ", stop="; stop printing object ")
OTHER = dict(feature=";TYPE:", width=";WIDTH:", start="; printing object ", stop="; stop printing object ")


def ring(polygon):
    return [polygon.exterior.coords]


class Slicer:
    """Replaces ``subprocess.Popen``. Draws one wall around every part and its support.

    ``parts`` maps names to (outline, support), both about the instance origin.
    ``support(angle)`` returns the centre lines for a part turned by that angle.
    """
    WIDTH = .4

    def __init__(self, parts, words=BAMBU):
        self.parts, self.words = parts, words
        self.runs = []          # what was printed: lists of (name, angle, x, y)
        self.copies = []        # entries of every rewritten copy
        self.commands = []
        self.fails = lambda printed: False
        self.returncode = 0
        self.hang = False
        self.killed = False
        self.polls = 0          # it takes this many before a slice is done

    @property
    def busy(self):
        """How many parts are being sliced right now."""
        return len(self.runs[-1]) if self.polls > 0 and not self.killed else 0

    def __call__(self, command, **options):
        assert options["executable"] == command[0]
        self.commands.append(command)
        with zipfile.ZipFile(command[-1]) as z:
            assert len(set(z.namelist())) == len(z.namelist())
            files = {name: z.read(name) for name in z.namelist()}
        self.copies.append(files)
        names = dict(re.findall(r'<object id="(\d+)">\s*<metadata key="name" value="([^"]*)"',
                                files["Metadata/model_settings.config"].decode()))
        printed = []
        for raw in re.findall(r"<item [^>]*>", files["3D/3dmodel.model"].decode()):
            if 'printable="1"' in raw:
                m = parse_transform(re.search(r'transform="([^"]+)"', raw)[1])
                printed.append((names[re.search(r'objectid="(\d+)"', raw)[1]],
                                math.degrees(math.atan2(m[1, 0], m[0, 0])) % 360, *m[:2, 3]))
        self.runs.append(printed)
        settings = json.loads(files["Metadata/project_settings.config"])
        self.scale = 100 / float(settings.get("filament_shrink", ["100%"])[0].strip("%"))
        self.offset = [float(v) for v in settings.get("extruder_offset", ["0x0"])[-1].split("x")]
        self.returncode, self.killed, self.polls = 0, False, 2
        if self.fails(printed):
            self.returncode = 1
            options["stdout"].write(b"[error]\t[12:00] ignored\n[2026] [error]   the mesh is broken\nfound error, exit\n")
        else:
            folder = command[command.index("--outputdir") + 1]
            with open(folder + "/plate_1.gcode", "w", encoding="utf-8", newline="\n") as file:
                file.write(self.gcode(printed))
        return self

    def poll(self):
        self.polls -= 1
        return None if (self.hang or self.polls > 0) and not self.killed else self.returncode

    def kill(self):
        self.killed = True

    def wait(self):
        assert self.killed

    def gcode(self, printed):
        w, out = self.words, ["M83", "G1 X1 Y1 F30000"]
        for n, (name, angle, x, y) in enumerate(printed):
            outline, support = self.parts[name]
            label, k = f"{name} id:{n} copy 0", self.scale
            wall = drawn(outline, [], angle, k).buffer(-self.WIDTH / 2, join_style="mitre")
            branches = [[(k * px, k * py) for px, py in line] for line in support(angle)]
            for feature, lines in (("Outer wall", ring(wall)), ("Support", branches), ("Support interface", branches)):
                out.append(w["start"] + label)
                # A feature is only written when it changes, here even before the label.
                out += [w["feature"] + feature, f"{w['width']}{self.WIDTH}"]
                for line in lines:
                    points = [(px + x - self.offset[0], py + y - self.offset[1]) for px, py in line]
                    out.append("G1 X{:.3f} Y{:.3f} F9000".format(*points[0]))
                    out += ["G1 X{:.3f} Y{:.3f} E.1".format(*p) for p in points[1:]]
                out.append(w["stop"] + label)
        return "\n".join(out) + "\n"


def drawn(outline, lines, angle=0, scale=1.):
    """The exact area of a part turned by ``angle`` with support along these centre lines."""
    def enlarged(shape):
        return affinity.scale(shape, scale, scale, origin=(0, 0))

    model = enlarged(affinity.rotate(outline, angle, origin=(0, 0)))
    if not lines:
        return model
    return model.union(enlarged(MultiLineString([list(line) for line in lines])).buffer(Slicer.WIDTH / 2, quad_segs=32))
