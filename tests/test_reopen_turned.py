"""For the merge with 0.10.0: a search on turned parts goes on after the window was closed and opened again."""

import threading

import numpy as np
import pytest

from orcanest.project3mf import Placement
from test_plugin import _wait, open_window, plugin_mod, wait_closed  # noqa: F401
from test_projections import arrange


def test_continue_after_reopening_with_turned_parts(plugin_mod, monkeypatch):
    pkg, reg = plugin_mod
    from orcanest.nesting import Nester
    rounds = []

    def search(solver):
        rounds.append(1)
        solver._improve([Placement(0, 20 + 18 * i, 20) for i in range(5)], "test")
        threading.Event().wait(.03)

    monkeypatch.setattr(Nester, "_search", search)
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    request = {"recipe": {"42": 1}, "params": {"max_count": 10, "time_limit": 1}}
    reset = []
    for angle in (134.5795, -32.4897, 0, *np.linspace(-170, 170, 9)):
        arrange(reg, (100, 100, angle))
        cap = pkg.OrcaNestScript()       # as after a new start of Orca, so the outline is calculated anew
        win = open_window(cap, reg)
        session = cap.active.session
        session.join()
        rounds.clear()
        win.kw["on_message"]({"type": "start", **request})
        session.join()
        elapsed, baseline = session.elapsed, session.baseline
        assert session.result.count == 5 and elapsed > 0
        win.close()
        wait_closed(cap)

        win = open_window(cap, reg)
        session = cap.active.session
        session.join()
        assert _wait(win, "restore")
        win.posted.clear()
        win.kw["on_message"]({"type": "start", **request})
        session.join()
        assert len(rounds) == 2 and session.result.count == 5
        if not (session.elapsed >= elapsed + .03 and session.baseline is baseline):
            reset.append(angle)
        win.close()
        wait_closed(cap)
    assert not reset
