"""Deterministic count-search traces captured from the v0.10.0 release wheel."""

from types import SimpleNamespace as NS

import pytest
from shapely.geometry import box

from orcanest import geometry, nesting, pipeline, tighten
from orcanest.nesting import Nester, NestParams
from orcanest.project3mf import Bed


# Objective, requested copies, turn, call budget, time remaining at entry.
F, K, X, Y = "Feasibility", "Knapsack", "OpenDimensionX", "OpenDimensionY"
UNLIMITED = [
    (F, 35, 0, 1, 20), (F, 17, 0, 1, 19), (F, 26, 0, 1, 18.7), (F, 30, 0, 1, 18.4),
    (F, 32, 0, 1, 18.1), (F, 31, 0, 1, 17.1), (K, 64, 0, .8, 16.1),
    (F, 31, 90, 1, 15.3), (F, 31, 180, 2, 14.3), (X, 31, 0, 2, 12.3),
    (F, 31, 270, 4, 10.3), (Y, 31, 0, 4, 6.3), (F, 31, 0, 2.3, 2.3),
]
UNREACHED = [
    (F, 22, 0, 1, 20), (F, 28, 0, 1, 19.7), (F, 32, 0, 1, 19.4), (F, 30, 0, 1, 18.4),
    (F, 31, 0, 1, 18.1), (K, 40, 0, .8, 17.1), (F, 31, 90, 1, 16.3),
    (F, 31, 180, 2, 15.3), (X, 31, 0, 2, 13.3), (F, 31, 270, 4, 11.3),
    (Y, 31, 0, 4, 7.3), (F, 31, 0, 3.3, 3.3),
]


@pytest.mark.parametrize("limit, expected, history", [
    (1000, UNLIMITED, [(1.3, 17), (1.6, 26), (1.9, 30)]),
    (40, UNREACHED, [(.3, 22), (.6, 28), (1.9, 30)]),
])
def test_count_search_matches_010(monkeypatch, limit, expected, history):
    now = 1000.
    clock = NS(time=lambda: now, perf_counter=lambda: now)
    for module in (nesting, pipeline, tighten):
        monkeypatch.setattr(module, "time", clock)
    calls = []

    def builder(self, objective, shape, way, copies, aspect=None, turn=0, more=0.):
        assert (way.name, aspect, more, self.params.margin, self.params.spacing) == ("90deg", None, 0, 3, 2)
        return str(objective).split(".")[-1], copies, turn

    def optimize(self, request, budget, callback):
        nonlocal now
        if self._remaining() < .05:
            return
        calls.append((*request, round(budget, 6), round(self._remaining(), 6)))
        objective, n, _ = request
        if n > 30 or objective in (X, Y):
            now += min(budget, self._remaining())
            return
        now += .3
        items = [NS(angle=0, item_type_id=0, bl_corner=NS(x=9+12.1*(i%7), y=9+12.1*(i//7))) for i in range(n)]
        callback(NS(number_of_items=lambda: n, number_of_bins=lambda: 1, bin=lambda i: NS(items=items)))

    monkeypatch.setattr(Nester, "_builder", builder)
    monkeypatch.setattr(Nester, "_optimize", optimize)
    fp = geometry.simplify_footprint(box(-5, -5, 5, 5), 100)
    job = pipeline.Job(None, ("a",), (1,), (fp,), Bed(box(0, 0, 100, 100)))
    result = pipeline.run(job, NestParams(limit, 2, 3, 20, 90, explicit_limit=limit == 40))
    assert calls == expected
    assert [(round(t, 6), n) for t, n in result.history] == history
    assert result.report.ok and result.count == 30 and "tighten" not in result.search
    assert result.elapsed == result.solve_elapsed == 20
    for i, p in enumerate(result.placements):
        assert (p.x, p.y, p.angle, p.part) == pytest.approx((13.7 + 12.1 * (i % 7), 25.8 + 12.1 * (i // 7), 0, 0))


@pytest.mark.parametrize("quantities,seeded", [((1, 2), False), ((1,), True), ((1, 2), True)])
def test_kit_and_incumbent_keep_full_count_budget(monkeypatch, quantities, seeded):
    from orcanest.project3mf import Placement

    now = 1000.
    clock = NS(time=lambda: now, perf_counter=lambda: now)
    for module in (nesting, pipeline, tighten):
        monkeypatch.setattr(module, "time", clock)
    calls = []

    def fail(self, instance, budget, callback):
        nonlocal now
        calls.append((self._probing, self.deadline - self.t0))
        now += min(budget, self._remaining())

    monkeypatch.setattr(Nester, "_optimize", fail)
    fp = geometry.simplify_footprint(box(-5, -5, 5, 5), 100)
    job = pipeline.Job(None, tuple("ab"[:len(quantities)]), quantities, (fp,) * len(quantities),
                       Bed(box(0, 0, 100, 100)))
    seed = [Placement(0, 15 + 15*i, 20, int(i > 0)) for i in range(sum(quantities))] if seeded else []
    phases = []
    result = pipeline.run(job, NestParams(12, 2, 3, 15, 90), incumbent=seed, on_phase=phases.append)
    assert (False, 15) in calls and all(deadline == 15 for probing, deadline in calls if not probing)
    assert result.solve_elapsed == pytest.approx(15, abs=.05)
    assert result.placements == seed and phases == ["finish"] and "tighten" not in result.search
