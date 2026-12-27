"""One projected outline for all copies of a mesh, and for every window until Orca quits."""

import threading
from types import SimpleNamespace as NS

import numpy as np
import pytest
import shapely

from conftest import prism
from orcanest import geometry as geo
from orcanest import pipeline
from orcanest.project3mf import BuildItem, Component, ObjectInfo, Scene
from test_plugin import _wait, add_model, open_window, plugin_mod, wait_closed  # noqa: F401

BODY = prism([(-128, -30), (128, -30), (128, 10), (100, -20), (-90, -20), (-90, 30), (-128, 30)], 40, (0, 0, -20),
             [[(-120, -10), (-100, -10), (-100, 15), (-115, 20)]])


def rot(axis, degrees):
    a = np.radians(degrees)
    m, (i, j) = np.eye(3), {"x": (1, 2), "y": (2, 0), "z": (0, 1)}[axis]
    m[i, i] = m[j, j] = np.cos(a)
    m[j, i], m[i, j] = np.sin(a), -np.sin(a)
    return m


def at(linear, x=0., y=0.):
    m = np.eye(4)
    m[:3, :3], m[:2, 3] = linear, (x, y)
    return m


class Plate(Scene):
    """Objects given as (mesh, instance matrices)."""

    def __init__(self, *objects, shrink="100%"):
        self.project_settings = {"filament_shrink": [shrink], "printable_area": ["0x0", "900x0", "900x900", "0x900"]}
        self.meshes = {str(i): mesh for i, (mesh, _) in enumerate(objects)}
        self.objects = {i: ObjectInfo(i, f"part {i}", [Component("", i, np.eye(4))],
                                      items=[BuildItem(i, m, "") for m in objects[int(i)][1]]) for i in self.meshes}

    def _mesh(self, path, objectid):
        return self.meshes[objectid]


def direct(plate, oid, i):
    """The outline as it was made for every angle on its own."""
    v, t = plate.world_mesh(oid, i)
    v[:, :2] = (v[:, :2] - plate.objects[oid].items[i].transform[:2, 3]) * 100 / plate.shrinkage[0]
    return geo.mesh_footprint(v, t)


@pytest.fixture
def calls(monkeypatch):
    made, project = [], geo.mesh_footprint
    monkeypatch.setattr(geo, "mesh_footprint", lambda *mesh: made.append(1) or project(*mesh))
    return made


POSES = {
    "plain": np.eye(3),
    "tilted": rot("y", 25) @ rot("x", 40),
    "mirrored": np.diag([-1., 1, 1]),
    "uneven": rot("x", 20) @ np.diag([1., .6, 1.7]),
    "axis up": np.array([[0., 0, -1], [0, 1, 0], [1, 0, 0]]),     # exact zeros, unlike a computed turn
    "axis down": rot("y", 90) @ rot("x", 15),
    "axis nearly up": rot("y", -90 + 1e-7),
    "upside down": rot("x", 180),
}


@pytest.mark.parametrize("shrink", ["100%", "99.5%"])
@pytest.mark.parametrize("pose", POSES)
def test_turned_copies_share_one_projection(calls, pose, shrink):
    angles = [134.5795, -32.4897, 0, 90, 180, 271.3]
    plate = Plate((BODY, [at(rot("z", a) @ POSES[pose], 50 * a, 30) for a in angles]), shrink=shrink)
    projections, backwards = pipeline.Projections(plate), pipeline.Projections(plate)
    order = range(len(angles))
    found = [projections.local("0", i) for i in order]
    assert len(calls) == 1
    other = [backwards.local("0", i) for i in reversed(order)][::-1]
    for i in order:
        assert shapely.hausdorff_distance(found[i], direct(plate, "0", i)) < 1e-6
        # It makes no difference which copy asks first. A union that is repeated on the 1e-6 mm grid
        # moves corners by up to that much, and rounding on Linux may lead there from one side only.
        assert shapely.hausdorff_distance(found[i], other[i]) < 2e-6


def test_a_part_that_is_not_turned_keeps_its_outline():
    plate = Plate((BODY, [at(np.eye(3)), at(np.eye(3), 100, 200)]), (BODY, [at(POSES["tilted"])]))
    projections = pipeline.Projections(plate)
    for oid in plate.objects:
        assert projections.local(oid, 0).equals_exact(direct(plate, oid, 0), 1e-12)
    # A mere move changes nothing at all.
    assert projections.local("0", 0) is projections.local("0", 1)


def test_noise_of_a_3mf_makes_no_new_projection(calls):
    rng = np.random.default_rng(1)
    pose = rot("x", 30) * 1.2345678950000001       # beside a rounding step
    copies = [at(rot("z", a) @ pose + rng.uniform(-1e-9, 1e-9, (3, 3))) for a in np.linspace(0, 360, 40)]
    projections = pipeline.Projections(Plate((BODY, copies)))
    for i in range(len(copies)):
        projections.local("0", i)
    assert len(calls) == 1


@pytest.mark.parametrize("scale", [.001, 1, 25.4])
def test_noise_grows_with_the_scale(calls, scale):
    # A 3MF has nine digits, whatever the size of the numbers.
    copies = [at(np.vectorize(lambda x: float(f"{x:.9g}"))(rot("z", a) @ rot("x", 30) * scale)) for a in np.linspace(0, 350, 40)]
    projections = pipeline.Projections(Plate((BODY, copies)))
    for i in range(len(copies)):
        projections.local("0", i)
    assert len(calls) == 1


@pytest.mark.parametrize("scale", [.001, 1, 25.4])
@pytest.mark.parametrize("change", [rot("x", np.degrees(1e-6)), rot("y", np.degrees(1e-6)), np.diag([1 + 1e-6, 1, 1]),
                                    np.eye(3) * (1 + 1e-6)])
def test_a_tiny_change_is_more_than_noise(calls, change, scale):
    pose = rot("y", 25) @ rot("x", 40) * scale
    projections = pipeline.Projections(Plate((BODY, [at(pose), at(rot("z", 70) @ change @ pose)])))
    projections.local("0", 0)
    projections.local("0", 1)
    assert len(calls) == 2


@pytest.mark.parametrize("pose", ["plain", "tilted", "uneven", "axis up"])
def test_later_windows_get_the_very_same_outline(pose):
    # To the last bit, or a search that goes on would take the part for a changed one.
    for angle in [134.5795, *np.linspace(-179, 179, 60)]:
        plate, shared = Plate((BODY, [at(rot("z", angle) @ POSES[pose])])), pipeline.SharedOutlines()
        first, *later = [pipeline.Projections(plate, shared).local("0", 0) for _ in range(3)]
        assert all(first.equals_exact(other, 0) for other in later)


def test_a_pose_between_two_outlines_stays_with_one():
    shared = pipeline.SharedOutlines()
    left, middle, right = (np.array([1, 1j * (1 + d), 0]) for d in (0, .8e-8, 1.6e-8))

    def ask(pose):
        return shared.get("mesh", pose, lambda plain: object())[0]

    first, second = ask(left), ask(right)
    assert first is not second and ask(middle) is first
    ask(left)       # now the one on the right is the least used
    assert ask(middle) is first


@pytest.mark.parametrize("change", [
    rot("x", 1), rot("y", 1), np.diag([1.001, 1, 1]), np.diag([1.001, 1.001, 1.001]), np.diag([-1., 1, 1]), np.diag([1., -1, 1])])
def test_every_other_pose_has_its_own_projection(calls, change):
    pose = rot("y", 25) @ rot("x", 40)
    projections = pipeline.Projections(Plate((BODY, [at(pose), at(rot("z", 70) @ change @ pose)])))
    projections.local("0", 0)
    projections.local("0", 1)
    assert len(calls) == 2


def test_shrinkage_has_its_own_projection(calls):
    shared = pipeline.SharedOutlines()
    for shrink in ("100%", "99.5%", "100%"):
        pipeline.Projections(Plate((BODY, [at(np.eye(3))]), shrink=shrink), shared).local("0", 0)
    assert len(calls) == 2


def test_only_solid_meshes_and_their_places_tell_objects_apart(calls):
    v, t = BODY
    moved = v.copy()
    moved[0, 0] -= 1       # as many points as before
    plate = Plate(((v.copy(), t.copy()), [at(rot("z", 10))]), (BODY, [at(rot("z", 80))]), (BODY, [at(np.eye(3))]),
                  ((moved, t), [at(np.eye(3))]), (BODY, [at(np.eye(3))]), ((v, t[::-1]), [at(np.eye(3))]))
    plate.objects["2"].components.append(Component("", "3", np.eye(4)))
    plate.objects["2"].parts["3"] = "modifier_part"
    plate.objects["4"].components[0].transform = at(np.eye(3), 1)
    projections = pipeline.Projections(plate)
    for oid in "012":
        projections.local(oid, 0)
    assert len(calls) == 1
    for n, oid in enumerate("345", 2):
        projections.local(oid, 0)
        assert len(calls) == n


def test_the_outline_unused_for_the_longest_time_goes_first():
    shared, made = pipeline.SharedOutlines(), []
    pose = np.array([1, 1j, 0])

    def ask(mesh):
        shared.get(mesh, pose, lambda plain: made.append(mesh))

    for n in range(200):
        ask(n)
    ask(0)
    ask(200)        # takes the place of 1
    made.clear()
    for n in (0, 2, 199, 200):
        ask(n)
    assert not made
    ask(1)
    assert made == [1] and len(shared._known) == 200


def test_many_threads_share_one_projection():
    shared, made, got = pipeline.SharedOutlines(), [], []
    started, release = threading.Event(), threading.Event()

    def project(plain):
        made.append(1)
        started.set()
        assert release.wait(5)
        if len(made) == 1:
            raise ValueError("no XY extent")     # must not block or spoil the store
        return "outline"

    def ask(turn):
        try:
            got.append(shared.get("mesh", np.array([1, 1j, 0]) * turn, project))
        except ValueError as exc:
            got.append(exc)

    threads = [threading.Thread(target=ask, args=(np.exp(1j * n),), daemon=True) for n in range(12)]
    for thread in threads:
        thread.start()
    assert started.wait(5)
    # What is known stays at hand while another outline is on its way.
    shared._known.append(["other", np.array([1, 1j, 0]), "ready", 0])
    assert shared.get("other", np.array([1, 1j, 0]), None)[0] == "ready"
    release.set()
    for thread in threads:
        thread.join(5)
    assert len(made) == 2 and len(got) == 12
    assert sum(isinstance(g, ValueError) for g in got) == 1 and sum(g[0] == "outline" for g in got if type(g) is tuple) == 11


# ------------------------------------------------------------------ in the window

def arrange(reg, *poses):
    """Copies of the square on the plate, each as (x, y, angle) and perhaps a matrix below the turn."""
    reg["instances"][:], reg["items"][:] = [], []
    for n, (x, y, angle, *pose) in enumerate(poses):
        matrix = at(rot("z", angle) @ (pose[0] if pose else np.eye(3)), x, y)
        matrix[2, 3] = 5
        reg["instances"].append(NS(id=lambda n=n: 55 + n, matrix=matrix.copy, printable=True, offset=lambda m=matrix: m[:3, 3],
                                   rotation=lambda a=angle: (0, 0, np.radians(a)), scaling_factor=lambda: (1, 1, 1),
                                   mirror=lambda: (1, 1, 1)))
        reg["items"].append(dict(index=n, id=55 + n, scale=[1, 1, 1], mirrored=False, printable=True,
                                 offset=[x, y, 5], rotation_deg=[0, 0, angle]))


@pytest.fixture
def window(plugin_mod, monkeypatch):
    """Opens the plugin, does something in the window, closes it and says how many meshes were projected."""
    pkg, reg = plugin_mod
    cap, made = pkg.OrcaNestScript(), []
    from orcanest import geometry
    project = geometry.mesh_footprint
    monkeypatch.setattr(geometry, "mesh_footprint", lambda *mesh: made.append(1) or project(*mesh))

    def visit(action=lambda win: None):
        made.clear()
        win = open_window(cap, reg)
        cap.active.session.join()
        assert _wait(win, "loaded")
        action(win)
        win.close()
        wait_closed(cap)
        assert not reg["errors"]
        return len(made)

    visit.cap, visit.reg, visit.pkg = cap, reg, pkg
    return visit


def nest(cap, **params):
    def action(win):
        win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"max_count": 3, "time_limit": 2, **params}))
        cap.active.session.join()
        assert _wait(win, "result")["valid"]
    return action


def test_a_mesh_is_projected_once_until_orca_quits(window):
    cap, reg = window.cap, window.reg
    arrange(reg, (40, 40, 0), (80, 40, 33), (120, 40, 134.5795), (160, 40, -90))
    square = NS(vertices=lambda: reg["vertices"], triangles=lambda: np.array([[0, 1, 2], [0, 2, 3]]))
    add_model(window.pkg, reg, 7, "separate", 1, 1, [(200, 200), (200, 150)])
    window.pkg.plugin.orca.host.model().objects()[1].volumes()[0].mesh = lambda: square
    assert window() == 1
    assert window() == 0
    # Another spacing, with a search
    assert window(nest(cap, spacing=5)) == 0
    # Moved and turned, then two more copies, then only one
    arrange(reg, (60, 40, 12), (90, 90, 33), (120, 40, 77), (160, 40, 5))
    assert window() == 0
    arrange(reg, *((30 + 30 * n, 40, 17 * n) for n in range(6)))
    assert window() == 0
    arrange(reg, (40, 40, 200))
    assert window(nest(cap)) == 0


def test_applying_keeps_the_outlines(window):
    cap, reg = window.cap, window.reg
    assert window() == 1

    def apply(win):
        nest(cap)(win)
        win.kw["on_message"](dict(type="apply", recipe={"42": 1}, params={"max_count": 3, "time_limit": 2}))

    assert window(apply) == 0
    assert len(reg["items"]) == 3 and cap.last is None
    # The stand-in for Orca only changes its list. Let the model follow.
    arrange(reg, *((*item["offset"][:2], item["rotation_deg"][2]) for item in list(reg["items"])))
    assert window() == 0


def test_a_changed_mesh_or_pose_is_projected_again(window):
    reg = window.reg
    arrange(reg, (100, 100, 20))
    assert window() == 1
    reg["vertices"][0, 0] -= 1      # IDs and the number of points stay the same
    assert window() == 1
    for pose in (rot("x", 10), np.diag([2., 1, 1]), np.diag([-1., 1, 1])):
        arrange(reg, (100, 100, 20, pose))
        assert window() == 1
    arrange(reg, (100, 100, 60))
    assert window() == 0


def test_an_outline_finished_after_closing_is_kept(plugin_mod, monkeypatch):
    pkg, reg = plugin_mod
    cap = pkg.OrcaNestScript()
    from orcanest import geometry
    project, made = geometry.mesh_footprint, []
    entered, release = threading.Event(), threading.Event()

    def slow(*mesh):
        made.append(1)
        entered.set()
        assert release.wait(10)
        return project(*mesh)

    monkeypatch.setattr(geometry, "mesh_footprint", slow)
    first = open_window(cap, reg)
    old = cap.active.session
    assert entered.wait(5)
    first.close()
    wait_closed(cap)
    # The next window opens while the last one still works on the same outline.
    second = open_window(cap, reg)
    session = cap.active.session
    release.set()
    old.join(10)
    session.join(10)
    assert _wait(second, "loaded") and len(made) == 1
    second.close()
    wait_closed(cap)
