"""Read an Orca/Bambu 3MF project and write a nested copy.

The root model is edited surgically (only the <build> block is regenerated)
so that namespace prefixes such as ``p:UUID`` / ``p:path`` - which Orca's
expat-based loader matches literally - are preserved byte for byte. Mesh
files, configs, materials and everything else are copied unchanged.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from functools import cached_property

import numpy as np
from shapely.geometry import Polygon

NS_CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
NS_PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
REL_3DMODEL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
ROOT_MODEL = "3D/3dmodel.model"
MODEL_SETTINGS = "Metadata/model_settings.config"
PROJECT_SETTINGS = "Metadata/project_settings.config"
SLICE_INFO = "Metadata/slice_info.config"

# Percentages left of a print after cooling, across and up. Orca enlarges prints accordingly.
SHRINKAGE = ("filament_shrink", "filament_shrinkage_compensation_z")

# Slice results that become stale once the layout changes.
_STALE_RE = re.compile(r"^Metadata/plate_\d+\.(gcode|gcode\.md5|json)$", re.IGNORECASE)


def parse_transform(s: str | None) -> np.ndarray:
    """3MF 'm00 m01 m02 m10 ... m32' (row-vector) -> 4x4 column-vector matrix."""
    m = np.eye(4)
    if not s:
        return m
    v = [float(x) for x in s.split()]
    if len(v) != 12:
        raise ValueError(f"bad transform: {s!r}")
    m[:3, :3] = np.array(v[:9]).reshape(3, 3).T
    m[:3, 3] = v[9:12]
    return m


def format_transform(m: np.ndarray) -> str:
    v = list(m[:3, :3].T.reshape(-1)) + list(m[:3, 3])
    out = []
    for x in v:
        x = 0.0 if abs(x) < 1e-12 else float(x)
        out.append(f"{x:.10g}")
    return " ".join(out)


def _norm(path: str) -> str:
    return path.lstrip("/")


def _parse_config_xml(raw: bytes) -> ET.Element:
    """Parse Orca config XML, tolerating undeclared prefixes.

    Orca writes e.g. ``<slic3rpe:shape .../>`` (text/emboss parts) without an
    xmlns declaration; its expat loader matches names literally. We declare
    such prefixes with a private URI and register them so that serialising
    writes the very same ``prefix:name`` back.
    """
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        text = raw.decode("utf-8")
        declared = set(re.findall(r'xmlns:([A-Za-z_][\w.-]*)=', text))
        prefixes = set(re.findall(r'</?([A-Za-z_][\w.-]*):[A-Za-z_]', text))
        prefixes |= set(re.findall(r'\s([A-Za-z_][\w.-]*):[\w.-]+\s*=\s*"', text))
        prefixes -= declared | {"xmlns", "xml"}
        decl = "".join(f' xmlns:{p}="urn:orcanest:undeclared:{p}"' for p in sorted(prefixes))
        for p in prefixes:
            ET.register_namespace(p, f"urn:orcanest:undeclared:{p}")
        m = re.search(r"<(?![?!])[A-Za-z_][\w.:-]*", text)
        return ET.fromstring((text[:m.end()] + decl + text[m.end():]).encode("utf-8"))


@dataclass
class Component:
    path: str            # zip entry holding the mesh object
    objectid: str        # object id inside that file
    transform: np.ndarray


@dataclass
class BuildItem:
    objectid: str
    transform: np.ndarray
    raw: str             # original XML text of the <item> element
    printable: bool = True


@dataclass
class ObjectInfo:
    id: str
    name: str
    components: list[Component]
    parts: dict[str, str] = field(default_factory=dict)   # part id -> subtype
    items: list[BuildItem] = field(default_factory=list)

    @property
    def instance_count(self) -> int:
        return len(self.items)


@dataclass
class Bed:
    shape: Polygon                       # printable area (plate 1, world coords)
    exclude: list[Polygon] = field(default_factory=list)   # always avoided
    prime_tower: Polygon | None = None   # avoided unless the user opts out

    @property
    def size(self) -> tuple[float, float]:
        x0, y0, x1, y1 = self.shape.bounds
        return x1 - x0, y1 - y0


@dataclass
class Placement:
    angle: float   # degrees, counter-clockwise about Z
    x: float       # world position of the instance origin
    y: float
    part: int = 0  # index into the job’s ordered object list


class Scene:
    """Geometry shared by a live Orca snapshot and a file-backed project."""
    objects: dict[str, ObjectInfo]
    project_settings: dict
    filaments: set[int] = frozenset()   # slots that print on this plate, if known

    def _mesh(self, path, objectid):
        raise NotImplementedError

    @cached_property
    def shrinkage(self) -> tuple[float, float]:
        """The percentages in force on this plate, across and up."""
        return shrinkage(self.project_settings, self.filaments)

    def bed(self) -> Bed | None:
        return bed_from_config(self.project_settings)

    def world_mesh(self, oid: str, instance: int = 0, solid_only: bool = True):
        """Vertices (world coords) and triangles of one instance of an object."""
        obj = self.objects[oid]
        item = obj.items[instance]
        vs, ts, off = [], [], 0
        for c in obj.components:
            if solid_only and obj.parts.get(c.objectid, "normal_part") != "normal_part":
                continue  # modifiers, negative volumes, support blockers/enforcers
            v, t = self._mesh(c.path, c.objectid)
            m = item.transform @ c.transform
            vs.append(v @ m[:3, :3].T + m[:3, 3])
            ts.append(t + off)
            off += len(v)
        if not vs:
            raise ValueError(f"object {oid} has no solid parts")
        return np.vstack(vs), np.vstack(ts)

    # ------------------------------------------------------------ writing

class Project3MF(Scene):
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        with zipfile.ZipFile(self.path) as z:
            self._infos = z.infolist()
            self._data = {i.filename: z.read(i.filename) for i in self._infos}
        self.root_path = self._find_root_model()
        self.root_text = self._data[self.root_path].decode("utf-8")
        self._mesh_cache: dict[tuple[str, str], tuple[np.ndarray, np.ndarray]] = {}
        self._parse_root()
        self._parse_model_settings()
        self.project_settings = self._load_project_settings()

    # ------------------------------------------------------------ reading
    def _find_root_model(self) -> str:
        rels = self._data.get("_rels/.rels")
        if rels:
            for rel in ET.fromstring(rels):
                if rel.get("Type") == REL_3DMODEL:
                    p = _norm(rel.get("Target", ""))
                    if p in self._data:
                        return p
        if ROOT_MODEL in self._data:
            return ROOT_MODEL
        raise ValueError("no 3D model found in 3MF")

    def _parse_root(self):
        root = ET.fromstring(self.root_text.encode("utf-8"))
        res = root.find(f"{{{NS_CORE}}}resources")
        self.objects: dict[str, ObjectInfo] = {}
        for obj in res.findall(f"{{{NS_CORE}}}object") if res is not None else []:
            oid = obj.get("id")
            comps = []
            cnode = obj.find(f"{{{NS_CORE}}}components")
            if cnode is not None:
                for c in cnode.findall(f"{{{NS_CORE}}}component"):
                    path = _norm(c.get(f"{{{NS_PROD}}}path") or self.root_path)
                    comps.append(Component(path, c.get("objectid"), parse_transform(c.get("transform"))))
            elif obj.find(f"{{{NS_CORE}}}mesh") is not None:
                comps.append(Component(self.root_path, oid, np.eye(4)))
            self.objects[oid] = ObjectInfo(oid, obj.get("name") or f"object {oid}", comps)

        # Objects referenced only as components of other objects are not top level.
        referenced = {c.objectid for o in self.objects.values() for c in o.components
                      if c.path == self.root_path and c.objectid != o.id}

        build = root.find(f"{{{NS_CORE}}}build")
        raws = self._raw_items()
        items = build.findall(f"{{{NS_CORE}}}item") if build is not None else []
        if len(raws) != len(items):
            raise ValueError("could not map build items")
        for el, raw in zip(items, raws):
            oid = el.get("objectid")
            if oid in self.objects:
                self.objects[oid].items.append(BuildItem(
                    oid, parse_transform(el.get("transform")), raw, el.get("printable", "1") != "0"))
        for oid in referenced:
            if not self.objects[oid].items:
                del self.objects[oid]

    def _build_span(self) -> tuple[int, int]:
        m = re.search(r"<build\b[^>]*/>|<build\b[^>]*>.*?</build>", self.root_text, re.DOTALL)
        if not m:
            raise ValueError("no <build> element")
        return m.start(), m.end()

    def _raw_items(self) -> list[str]:
        s, e = self._build_span()
        return re.findall(r"<item\b[^>]*?/>|<item\b[^>]*?[^/]>.*?</item>", self.root_text[s:e], re.DOTALL)

    def _parse_model_settings(self):
        self.settings_xml = None
        raw = self._data.get(MODEL_SETTINGS)
        if not raw:
            return
        self.settings_xml = _parse_config_xml(raw)
        for obj in self.settings_xml.findall("object"):
            info = self.objects.get(obj.get("id"))
            if info is None:
                continue
            for md in obj.findall("metadata"):
                if md.get("key") == "name" and md.get("value"):
                    info.name = md.get("value")
            for part in obj.findall("part"):
                info.parts[part.get("id")] = part.get("subtype", "normal_part")

    def _load_project_settings(self) -> dict:
        raw = self._data.get(PROJECT_SETTINGS)
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _sub_meshes(self, path: str) -> None:
        root = ET.fromstring(self._data[path])
        res = root.find(f"{{{NS_CORE}}}resources")
        for obj in res.findall(f"{{{NS_CORE}}}object"):
            mesh = obj.find(f"{{{NS_CORE}}}mesh")
            if mesh is None:
                continue
            vs = mesh.find(f"{{{NS_CORE}}}vertices")
            ts = mesh.find(f"{{{NS_CORE}}}triangles")
            v = np.array([(float(e.get("x")), float(e.get("y")), float(e.get("z"))) for e in vs], dtype=np.float64)
            t = np.array([(int(e.get("v1")), int(e.get("v2")), int(e.get("v3"))) for e in ts], dtype=np.int64)
            self._mesh_cache[(path, obj.get("id"))] = (v.reshape(-1, 3), t.reshape(-1, 3))

    def _mesh(self, path: str, oid: str) -> tuple[np.ndarray, np.ndarray]:
        if (path, oid) not in self._mesh_cache:
            self._sub_meshes(path)
        if (path, oid) not in self._mesh_cache:
            raise ValueError(f"mesh {oid} not found in {path}")
        return self._mesh_cache[(path, oid)]

    def write_nested(self, oid: str, placements: list[Placement], out_path: str,
                     plate_id: str = "1") -> str:
        out_path = os.path.abspath(out_path)
        if os.path.normcase(out_path) == os.path.normcase(self.path):
            raise ValueError("refusing to overwrite the original project")
        if not placements:
            raise ValueError("no placements to write")
        obj = self.objects[oid]
        template = obj.items[0]
        t0 = template.transform

        from .geometry import rotation_z
        new_items = []
        for p in placements:
            m = np.eye(4)
            m[:3, :3] = rotation_z(p.angle)[:3, :3] @ t0[:3, :3]
            m[:3, 3] = (p.x, p.y, t0[2, 3])
            raw = re.sub(r'(\btransform=")[^"]*(")', lambda mm: mm.group(1) + format_transform(m) + mm.group(2),
                         template.raw, count=1)
            if "transform=" not in raw:
                raw = raw.replace("<item", f'<item transform="{format_transform(m)}"', 1)
            raw = re.sub(r'(\bp:UUID=")[^"]*(")', lambda mm: mm.group(1) + str(uuid.uuid4()) + mm.group(2), raw, count=1)
            new_items.append(raw)

        # --- root model: regenerate <build>, keeping other objects' items verbatim
        s, e = self._build_span()
        block = self.root_text[s:e]
        head = re.match(r"<build\b[^>]*?(?=/?>)", block).group(0)
        kept, inserted = [], False
        for raw in self._raw_items():
            if re.search(rf'\bobjectid="{re.escape(oid)}"', raw):
                if not inserted:
                    kept.extend(new_items)
                    inserted = True
            else:
                kept.append(raw)
        indent = "\n  "
        new_block = head + ">" + "".join(indent + k for k in kept) + "\n </build>"
        files = {self.root_path: (self.root_text[:s] + new_block + self.root_text[e:]).encode("utf-8")}

        if self.settings_xml is not None:
            files[MODEL_SETTINGS] = self._new_model_settings(oid, len(placements), plate_id)
        if SLICE_INFO in self._data:
            files[SLICE_INFO] = self._clean_slice_info()

        deleted = {n for n in self._data if _STALE_RE.match(n)}
        self._write_zip(out_path, files, deleted)
        return out_path

    def _new_model_settings(self, oid: str, count: int, plate_id: str) -> bytes:
        root = _parse_config_xml(self._data[MODEL_SETTINGS])

        def md(el, key):
            for m in el.findall("metadata"):
                if m.get("key") == key:
                    return m
            return None

        ids = [int(v) for v in (m.get("value") for m in root.iter("metadata") if m.get("key") == "identify_id")
               if v and v.lstrip("-").isdigit()]
        next_id = max(ids + [0]) + 1

        plates = root.findall("plate")
        target = None
        for plate in plates:
            for mi in list(plate.findall("model_instance")):
                m = md(mi, "object_id")
                if m is not None and m.get("value") == oid:
                    plate.remove(mi)
            pid = md(plate, "plater_id")
            if pid is not None and pid.get("value") == plate_id:
                target = plate
            # invalidate slice results
            g = md(plate, "gcode_file")
            if g is not None:
                g.set("value", "")
            pb = md(plate, "pattern_bbox_file")
            if pb is not None:
                plate.remove(pb)
        if target is None and plates:
            target = plates[0]
        if target is not None:
            for i in range(count):
                mi = ET.SubElement(target, "model_instance")
                for k, v in (("object_id", oid), ("instance_id", str(i)), ("identify_id", str(next_id + i))):
                    ET.SubElement(mi, "metadata", key=k, value=v)

        asm = root.find("assemble")
        if asm is not None:
            tmpl = None
            for it in list(asm.findall("assemble_item")):
                if it.get("object_id") == oid:
                    if tmpl is None or it.get("instance_id") == "0":
                        tmpl = it
                    asm.remove(it)
            if tmpl is not None:
                for i in range(count):
                    it = ET.SubElement(asm, "assemble_item", dict(tmpl.attrib))
                    it.set("instance_id", str(i))

        ET.indent(root, space="  ")
        return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n"

    def _clean_slice_info(self) -> bytes:
        root = _parse_config_xml(self._data[SLICE_INFO])
        for plate in root.findall("plate"):
            root.remove(plate)
        ET.indent(root, space="  ")
        return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n"

    def _write_zip(self, out_path: str, files: dict[str, bytes], deleted: set[str]):
        d = os.path.dirname(out_path) or "."
        fd, tmp = tempfile.mkstemp(suffix=".3mf.tmp", dir=d)
        os.close(fd)
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
                for info in self._infos:
                    name = info.filename
                    if name in deleted:
                        continue
                    data = files.get(name, self._data[name])
                    zi = zipfile.ZipInfo(name, date_time=info.date_time)
                    zi.compress_type = info.compress_type
                    zi.external_attr = info.external_attr
                    z.writestr(zi, data)
            os.replace(tmp, out_path)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise


def _points_polygon(v) -> Polygon | None:
    """Orca point list ('0x0,256x0,...' or ['0x0', ...]) -> polygon."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.split(",")
    pts = []
    try:
        for p in v:
            x, y = str(p).strip().lower().split("x")
            pts.append((float(x), float(y)))
    except ValueError:
        return None
    if len(pts) < 3:
        return None
    poly = Polygon(pts)
    return poly if poly.is_valid and poly.area > 0 else None


def bed_from_config(cfg: dict | None) -> Bed | None:
    if not cfg:
        return None
    area = _points_polygon(cfg.get("printable_area"))
    if area is None:
        return None
    excl = [p for p in (_points_polygon(cfg.get("bed_exclude_area")),) if p is not None]
    if _truthy(cfg.get("enable_wrapping_detection")):
        for key in ("wrapping_exclude_area", "head_wrap_detect_zone"):
            p = _points_polygon(cfg.get(key))
            if p is not None:
                excl.append(p)
    return Bed(area, excl, _prime_tower(cfg))


def _first(v):
    if isinstance(v, (list, tuple)):
        return v[0] if v else None
    if isinstance(v, str) and "," in v:
        return v.split(",")[0]
    return v


def _truthy(v) -> bool:
    return str(_first(v) if v is not None else "").strip().lower() in ("1", "true")


def shrinkage(cfg: dict, filaments=()) -> tuple[float, float]:
    """``SHRINKAGE`` for a plate printed with these filament slots."""
    columns = []
    for key in SHRINKAGE:
        values = cfg.get(key) or "100%"
        values = values if isinstance(values, list) else values.split(",")
        columns.append([float(v.strip(" %")) for v in values])

    def slot(n):
        return tuple(column[n - 1] if n <= len(column) else column[0] for column in columns)

    found = {slot(n + 1) for n in range(max(map(len, columns)))}
    if len(found) > 1 and filaments:
        found = {slot(n) for n in filaments}
        if len(found) > 1:
            return 100.0, 100.0     # Orca makes up for nothing when filaments disagree
    return min(found)               # not knowing the filaments, expect the largest print


def has_support(cfg: dict) -> bool:
    """Whether Orca prints support or a raft with these settings."""
    def layers(key):
        try:
            return float(_first(cfg.get(key)))
        except (TypeError, ValueError):
            return 0
    return _truthy(cfg.get("enable_support")) or layers("enforce_support_layers") > 0 or layers("raft_layers") > 0


def _prime_tower(cfg: dict) -> Polygon | None:
    """Keep-out box of the prime (wipe) tower of plate 1.

    Orca rejects plates whose objects overlap the tower position, even for
    single-colour prints, so the box is a square of the tower width plus its
    brim, anchored at (wipe_tower_x, wipe_tower_y).
    """
    if not _truthy(cfg.get("enable_prime_tower")):
        return None
    try:
        x = float(_first(cfg.get("wipe_tower_x")))
        y = float(_first(cfg.get("wipe_tower_y")))
        w = float(_first(cfg.get("prime_tower_width")) or 35)
        brim = float(_first(cfg.get("prime_tower_brim_width")) or 3)
    except (TypeError, ValueError):
        return None
    brim = max(brim, 0.0) if brim >= 0 else 3.0   # -1 = auto
    x0, y0, x1, y1 = x - brim, y - brim, x + w + brim, y + w + brim
    area = _points_polygon(cfg.get("printable_area"))
    if area is not None:   # Orca keeps the tower inside the plate: shift it back in
        bx0, by0, bx1, by1 = area.bounds
        dx = min(0.0, bx1 - x1) + max(0.0, bx0 - x0)
        dy = min(0.0, by1 - y1) + max(0.0, by0 - y0)
        x0, x1, y0, y1 = x0 + dx, x1 + dx, y0 + dy, y1 + dy
    return Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def nested_path(path: str) -> str:
    base, ext = os.path.splitext(path)
    if base.lower().endswith(".gcode"):
        base = base[:-6]
    return f"{base}_nested{ext or '.3mf'}"
