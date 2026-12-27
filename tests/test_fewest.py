"""Copies on other plates decide how few this plate may hold, and that is said before a search and not only by Apply."""

import itertools

import pytest

from orcanest.project3mf import Placement
from page_window import PageWindow
from test_plugin import add_model, add_sibling, open_window, opened, plugin_mod, reopened, wait_closed  # noqa: F401
from test_plugin_supports import orca  # noqa: F401

REASON = "「square」本盘至少要保留 {} 件。Orca 只能从列表末尾删除副本，再少就会删到本盘以外的副本。"
SPLIT = "在 Orca 中选中本盘的副本，右键「设置为独立对象」。"


def spread(reg, *plates):
    """The square on these plates, in Orca's order. The first copy is there already."""
    reg["other_plates"][55] = plates[0]
    for plate in plates[1:]:
        add_sibling(reg, plate)


def finds(monkeypatch, *counts, wait=False):
    """Every search ends with the next one of these counts."""
    from orcanest.nesting import Nester
    counts = iter(counts)

    def search(solver):
        solver._improve([Placement(0, 20 + (10 + 2 * max(5, solver.params.spacing)) * i, 20) for i in range(next(counts))], "test")
        if wait:
            solver.cancel.wait(5)

    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", search)


def close(cap, win):
    win.close()
    wait_closed(cap)


def test_the_rule_is_the_one_of_the_final_check(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    project = cap.active.session.project
    data = project.rows["42"]["instances"][0][1]
    for plates in itertools.chain(*(itertools.product((0, 1, -1), repeat=n) for n in range(1, 6))):
        if 0 not in plates:
            continue
        project.rows["42"]["instances"] = {n: (plate, data) for n, plate in enumerate(plates)}
        for count in range(1, 7):
            # What is deleted from the end must all lie on this plate.
            total = plates.count(1) + plates.count(-1) + count
            fits = all(plate == 0 for plate in plates[total:])
            assert fits == (count >= project.fewest("42"))
            try:
                project._plan_object("42", [Placement(0, 0, 0)] * count, False)
                assert fits
            except ValueError:
                assert not fits
            project._plan_object("42", [Placement(0, 0, 0)] * count, True)
    close(cap, win)


@pytest.mark.parametrize("chinese, text", [
    (True, REASON.format(3) + "\n请把上限提高到至少 3 件，或先" + SPLIT),
    (False, "square · This plate has to keep at least 3 copies. Orca only removes copies from the end of its list, and fewer would "
            "remove some outside this plate.\nRaise the limit to at least 3, or first select the copies on this plate in "
            "Orca and use Set as An Individual Object.")])
def test_a_limit_that_is_too_low_is_refused_before_any_work(orca, monkeypatch, chinese, text):
    pkg, reg = orca
    spread(reg, 0, 0, 0, 1)
    if not chinese:
        monkeypatch.setattr(pkg.plugin.orca.host, "app_language", lambda: "en_US")
    cap, win, reg = opened(orca)
    session = cap.active.session
    session.join()
    win.posted.clear()
    win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"max_count": 2, "time_limit": 1}))
    assert win.posted == [dict(type="error", message=text, retain=False)]
    assert not session.busy and session.waiting is None and session.request is None and not reg["exports"]
    # Three are enough, and filling gaps removes nothing at all.
    for params in {"max_count": 3}, {"max_count": 1, "keep": True}:
        win.posted.clear()
        win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"time_limit": 1, **params}))
        assert win.posted == [{"type": "copy"}]
        win.kw["on_message"]({"type": "cancel"})
    close(cap, win)


def test_kits_count_whole_sets(plugin_mod):
    pkg, reg = plugin_mod
    spread(reg, 0, 0, 0, 0, 0, 1)
    add_model(pkg, reg, 7, "clip", 17, 6, [(5, 60), (300, 75)], other_plate=True)
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    session._spawn = lambda *args, **kw: None
    for quantity, sets in ((1, 5), (2, 3), (5, 1)):
        for limit in range(1, 6):
            request = {"42": quantity, "7": 1}, {"max_count": limit}
            if limit >= sets:
                session.start(*request)
                continue
            with pytest.raises(ValueError) as error:
                session.start(*request)
            assert str(error.value).startswith(REASON.format(5) + f"\n请把上限提高到至少 {sets} 套，或先")
    close(cap, win)


@pytest.mark.parametrize("chinese, advice", [
    (True, "受 Orca 每个模型 1000 个实例的限制，最多只能排 1 套。请先" + SPLIT),
    (False, "Orca's limit of 1000 instances per object only leaves room for 1 set. First select the copies on this plate in "
            "Orca and use Set as An Individual Object.")])
def test_the_limit_of_orca_can_be_too_low_as_well(plugin_mod, monkeypatch, chinese, advice):
    pkg, reg = plugin_mod
    spread(reg, 0, 0, 0, *[1] * 997)
    if not chinese:
        monkeypatch.setattr(pkg.plugin.orca.host, "app_language", lambda: "en_US")
    cap, win, reg = opened(plugin_mod)
    cap.active.session.join()
    win.kw["on_message"](dict(type="start", recipe={"42": 2}, params={"max_count": ""}))
    message = win.posted[-1]["message"]
    assert message.splitlines()[1] == advice and ("3 件" if chinese else "3 copies") in message
    close(cap, win)


@pytest.mark.parametrize("plates", [(0, 0, 0, 0), (1, 2, 0, 0, 0)])
def test_nothing_changes_if_no_later_copy_lies_elsewhere(plugin_mod, monkeypatch, plates):
    pkg, reg = plugin_mod
    spread(reg, *plates)
    finds(monkeypatch, 1)
    with PageWindow(pkg, reg) as page:
        page.action("$('max_count').value=1;$('spacing').value=1;$('start').click()")
        page.settle()
        assert page.state["haveResult"] and not page.state["apply"]["hidden"] and "不能应用" not in page.state["warning"]
        page.action("$('apply').click()")
        assert not page.win.open
    assert not reg["errors"] and len(reg["items"]) == sum(plate != 0 for plate in plates) + 1


BLOCKED = ("这个布局不能应用。" + REASON + "\n请延长搜索、减小间距，或先" + SPLIT)


@pytest.mark.parametrize("stop", [False, True])
def test_a_result_below_it_is_shown_and_explained_but_not_offered(plugin_mod, monkeypatch, stop):
    pkg, reg = plugin_mod
    spread(reg, 0, 0, 0, 0, 1)      # all in one place, so that the current layout is no way out
    finds(monkeypatch, 3, 2, 5, wait=stop)

    def search(page):
        page.action("$('start').click()")
        if stop:
            for _ in range(200):
                if page.session._checkpoint:
                    break
                page.session.join(.02)
            page.action("$('stop').click()")
        page.settle()

    with PageWindow(pkg, reg) as page:
        page.action("$('max_count').value=8")
        for count in 3, 2:      # the second one continues
            search(page)
            state = page.state
            assert state["count"] == f"{count} 件" and page.session.result.count == count
            assert not state["haveResult"] and state["apply"]["hidden"] and state["applySlice"]["hidden"]
            assert state["warning"].splitlines()[-2:] == BLOCKED.format(4).splitlines()
            assert state["start"] == "继续优化" and any(BLOCKED.format(4) in line for line in state["logs"])
            assert not page.session.can_apply and page.session._candidate is None
        # The final check stands on its own.
        page.win.kw["on_message"](dict(page.sent[-1], type="apply", run=page.state["run"], **dict(zip(
            ("recipe", "params"), page.session.request))))
        assert page.win.open and "其他盘" in page.win.posted[-1]["message"] and len(reg["items"]) == 5
        search(page)
        assert page.state["count"] == "5 件" and page.state["haveResult"] and not page.state["apply"]["hidden"]
        assert "不能应用" not in page.state["warning"]


def test_a_result_below_it_is_not_restored(plugin_mod, monkeypatch):
    reg = plugin_mod[1]
    spread(reg, 0, 0, 0, 0, 1)
    finds(monkeypatch, 3)
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"max_count": 8, "time_limit": 1}))
    session.join()
    assert session.result.count == 3 and session.result.report.ok
    close(cap, win)
    win, kinds = reopened(cap, reg)
    assert "restore" not in kinds and "result" not in kinds and cap.active.session.result is None
    close(cap, win)


def test_a_smaller_result_does_not_replace_the_kept_one(plugin_mod, monkeypatch):
    """Larger spacing finds too few. Back at the old one, the search starts from the good layout again."""
    reg = plugin_mod[1]
    spread(reg, 0, 0, 0, 0, 1)
    finds(monkeypatch, 5, 3, 0)
    cap, win, reg = opened(plugin_mod)
    session = cap.active.session
    session.join()
    for spacing, count, usable in ((2, 5, True), (15, 3, False), (2, 5, True)):
        win.kw["on_message"]({"type": "discard"})
        win.kw["on_message"](dict(type="start", recipe={"42": 1}, params={"max_count": 8, "time_limit": 1, "spacing": spacing}))
        session.join()
        assert (session.result.count, session.can_apply) == (count, usable)
    assert session.result.source == "previous"
    close(cap, win)
