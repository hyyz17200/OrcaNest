"""What the window says during a search and after it, in few words that ask only for what matters."""

import json
import re

import numpy as np
import pytest

from orcanest import outcome
from orcanest.ui_page import page_html
from page_window import PageWindow
from test_page import run
from test_page_continuation import CLOCK
from test_plugin import _wait, open_window, opened, plugin_mod, wait_closed  # noqa: F401

VIEW = """
const view=()=>({count:$('count').textContent,was:$('was').textContent,orange:$('was').className==='fewer',reduced,
  warning:$('resultWarning').hidden?'':$('resultWarning').textContent,title:$('count').title,status:$('status').textContent});
const base={count:18,sets:18,counts:[18],valid:true,fixed_valid:true,notice:''};
const mixed=(...n)=>n.flatMap((k,i)=>Array(k).fill([10,20,0,i]));
"""


@pytest.mark.parametrize("chinese, warning", [
    (False, "body: 18 → 10"), (True, "body：18 → 10")])
def test_more_sets_are_not_shown_as_a_loss(chinese, warning):
    """The salamander: 18 + 1 + 1 parts became 10 sets of three."""
    during, after = run(CLOCK + VIEW + """
load(part('body.stl',18,1),part('b',1,1),part('c',1,1));$('start').click();
const b={...base,count:20,sets:1,counts:[18,1,1],valid:false};
preview({ids:['body.stl','b','c'],turned:[false,false,false],baseline:b,poses:mixed(10,10,10),improved:true});const during=view();
finish(30,{baseline:b,poses:mixed(10,10,10),reduction:{any:false}});
console.log(JSON.stringify([during,view()]));
""", chinese)
    for state in during, after:
        assert not state["orange"] and not state["reduced"] and state["warning"] == warning
        assert warning in state["title"]
        assert "constraints" not in state["warning"] and "约束" not in state["warning"]
    assert after["status"] == ("已完成" if chinese else "Done")


@pytest.mark.parametrize("chinese, warning", [
    (False, "a: 9 → 2, b: 9 → 2 and 1 more"), (True, "a：9 → 2、b：9 → 2 等，另有 1 个")])
def test_two_losses_are_named_and_the_rest_counted(chinese, warning):
    state = run(CLOCK + VIEW + """
load(part('a',9,1),part('b',9,1),part('c',9,1));$('start').click();
preview({ids:['a','b','c'],turned:[false,false,false],baseline:{...base,count:27,sets:9,counts:[9,9,9]},poses:mixed(2,2,2)});
console.log(JSON.stringify(view()));
""", chinese)
    assert state["orange"] and state["reduced"] and state["warning"] == warning
    assert re.search(r"c[:：] ?9 → 2", state["title"])


def test_a_smaller_total_is_orange_and_one_object_needs_no_second_line():
    state = run(CLOCK + VIEW + """
load(part('a',18,1));$('start').click();preview({baseline:base,poses:poses(17)});console.log(JSON.stringify(view()));
""", False)
    assert state["orange"] and state["was"] == "(was 18)" and state["warning"] == ""


def test_the_notice_about_parts_that_stay_is_the_same_during_and_after():
    states = run(CLOCK + VIEW + """
load(part('a',18,1));$('start').click();const b={...base,fixed_valid:false,notice:'NOTICE'};
preview({baseline:b,poses:poses(18)});const during=view();finish(18,{baseline:b,cap:'EDGE',hints:'QUIET'});
console.log(JSON.stringify([during,view()]));
""", False)
    assert [s["warning"] for s in states] == ["NOTICE", "NOTICE\nEDGE"]
    assert "QUIET" in states[1]["title"]


@pytest.mark.parametrize("filling, issues, english, chinese", [
    (False, 1, "1 conflict among parts that stay. Please check.", "未勾选的零件有 1 处距离不足，请核对"),
    (False, 3, "3 conflicts among parts that stay. Please check.", "未勾选的零件有 3 处距离不足，请核对"),
    (True, 3, "3 conflicts among parts that stay. Please check.", "保留的零件有 3 处距离不足，请核对"),
    (False, 0, "A part that stays has support at the edge of the bed. Please check.", "未勾选的零件有支撑碰到热床边缘，请核对"),
])
def test_words_of_the_notice(filling, issues, english, chinese):
    from orcanest.i18n import chinese as locale
    baseline = outcome.Baseline(fixed_valid=False, fixed_issues=issues, filling=filling)
    for zh, text in ((False, english), (True, chinese)):
        token = locale.set(zh)
        try:
            assert baseline.message()["notice"] == text
        finally:
            locale.reset(token)


def test_last_find_moves_in_steps():
    out = run(CLOCK + VIEW + """
load(part('a',18,1));$('time_limit').value=300;$('start').click();preview({limit:300,baseline:base,poses:poses(20),improved:true});
const out=[];for(const s of [0,9,1,9,1,39,1,59,1]){advance(1000*s);out.push(view().status)}console.log(JSON.stringify(out));
""", False)
    assert out == [f"Last find {t}" for t in ("just now", "just now", "10 s ago", "10 s ago", "20 s ago", "50 s ago",
                                              "1 min ago", "1 min ago", "2 min ago")]


def test_english_singular():
    out = run(CLOCK + VIEW + """
const out=[],one={count:1,sets:1,counts:[1],valid:true,fixed_valid:true,notice:'',retained:1,kept_objects:true,objects:true};
load(part('a',1,1));$('start').click();preview({baseline:one,poses:poses(1)});out.push(view());
preview({baseline:one,poses:poses(2)});out.push(view());
load(part('a',1,1));$('keep').click();$('start').click();preview({kept:1,baseline:one,poses:poses(1)});out.push(view());
load(part('a',5,5));$('start').click();preview({baseline:{...one,count:5,counts:[5],objects:false},poses:poses(5)});out.push(view());
preview({baseline:{...one,count:10,sets:2,counts:[10],objects:false},poses:poses(5)});out.push(view());
load(Object.assign(part('a',1,1),{parts:2}));out.push(view());
console.log(JSON.stringify(out));
""", False)
    assert [s["count"] for s in out] == ["1 layout object", "2 layout objects", "Added 1 layout object", "1 set", "1 set", "1 layout object"]
    assert [s["was"] for s in out[:4]] == ["(was 1 object)", "(was 1 object)", "(1 object kept)", "(was 1)"]
    assert "1 complete set ·" in out[3]["title"] and "-1 set" in out[4]["title"]
    for state in out:
        assert not re.search(r"\b1 (sets|parts|complete sets|layout objects|objects)\b", json.dumps(state))


def test_english_singular_in_the_log(monkeypatch):
    from types import SimpleNamespace as NS
    from orcanest.session import Session
    base = outcome.Baseline(count=1, sets=1, valid=True, objects=True, kept_objects=True, reason="ok", counts=(1,), retained=1)
    result = NS(count=1, sets=1, baseline=base, placements=[], job=NS(kept=0, ids=("a",), quantities=(1,), project=None))
    kept = NS(count=1, sets=1, baseline=base, placements=[], job=NS(kept=1, ids=("a", "b"), quantities=(1, 1), project=None))
    texts = [f(r) for r in (result, kept) for f in (Session._amount, outcome.comparison, outcome.details)]
    assert Session._amount(kept) == "1 layout object kept + 1 set · 1 layout object added"
    for text in texts:
        assert not re.search(r"\b1 (sets|parts|complete sets|layout objects)\b", text), text


def _contrast(a, b):
    def light(colour):
        return sum(w * (c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4)
                   for w, c in zip((.2126, .7152, .0722), (x / 255 for x in colour)))
    low, high = sorted((light(a), light(b)))
    return (high + .05) / (low + .05)


@pytest.mark.parametrize("bg, fg", [("2b2b2b", "fafafa"), ("ffffff", "363636")])
@pytest.mark.parametrize("name", ["warn", "error"])
def test_warnings_are_readable_without_a_declared_colour_scheme(name, bg, fg):
    """The page falls back to dark colours, whatever scheme the browser takes. Orca's own colours are the two pairs."""
    rgb = lambda text: [int(text[k:k + 2], 16) for k in (0, 2, 4)]
    colour = re.search(rf"--{name}:([^;}}]+)", page_html())[1]
    mixed = re.fullmatch(r"color-mix\(in srgb,#(\w{6}) (\d+)%,var\(--fg\)\)", colour)
    share = int(mixed[2]) / 100
    assert _contrast([share * a + (1 - share) * b for a, b in zip(rgb(mixed[1]), rgb(fg))], rgb(bg)) >= 4.5
    flag = re.search(r"#flag\{[^}]*background:#(\w{6});color:#fff", page_html())[1]
    assert _contrast(rgb(flag), (255, 255, 255)) >= 4.5


def test_copies_at_another_height_are_named(plugin_mod):
    from test_keep import add_copy
    pkg, reg = plugin_mod
    add_copy(reg, 30, 40, 30)
    add_copy(reg, 60, 40, 0)
    for z, expected in ((.001, False), (3., True)):
        matrix = np.array(reg["instances"][-1].matrix())
        matrix[2, 3] = reg["instances"][0].matrix()[2, 3] + z
        reg["instances"][-1].matrix = matrix.copy
        reg["instances"][-1].offset = lambda at=matrix[:3, 3]: at
        reg["items"][-1]["offset"][2] = float(matrix[2, 3])
        with PageWindow(pkg, reg) as page:
            assert ("首个副本" in page.state["poseWarning"]) == expected
            assert not expected or page.state["poseTitle"].endswith("3")


def test_an_apply_that_does_not_match_gets_an_answer_and_applies_nothing(plugin_mod, monkeypatch):
    from orcanest.nesting import Nester
    from orcanest import orca_bridge
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: None)
    pkg, reg = plugin_mod
    with PageWindow(pkg, reg) as page:
        page.action("$('start').click()")
        page.settle()
        with monkeypatch.context() as broken:       # Orca cannot be read for a moment, so the page is one run ahead
            broken.setattr(orca_bridge, "LiveProject", lambda *args: (_ for _ in ()).throw(RuntimeError("busy")))
            page.action("$('start').click()")
        assert page.state["haveResult"] and page.state["run"] != page.session._client_run
        page.action("$('apply').click()")
        assert page.win.open and page.cap.active.plan is None
        assert "没有应用" in page.state["status"] and page.state["apply"]["hidden"]
        # An old message must not disturb the run that the page is at now.
        page.win.kw["on_message"]({"type": "apply", "run": 0, "recipe": {}, "params": {}})
        page.action("$('start').click()")
        page.settle()
        assert page.state["haveResult"] and "没有应用" not in page.state["status"]
        page.action("$('apply').click()")
        assert not page.win.open


def test_sections_open_on_their_own_and_a_restored_one_does_not_move_the_page():
    out = run("""
let moved=0;$('logs').scrollIntoView=()=>moved++;$('log').scrollHeight=500;const out=[];
const user=(id,open)=>{$(id).open=open;$(id).ontoggle();out.push([sent.at(-1),moved])};
onMsg({type:'init',params:{},column:0,advanced:false,log:true});$('logs').ontoggle();$('more').ontoggle();
out.push([$('more').open,$('logs').open,$('log').scrollTop,moved,sent.filter(m=>m.type==='sections').length]);
user('more',true);user('logs',false);user('logs',true);user('more',false);
onMsg({type:'init',params:{},column:0});out.push([$('more').open,$('logs').open]);
console.log(JSON.stringify(out));
""")
    said = lambda advanced, log: dict(type="sections", advanced=advanced, log=log)
    assert out == [[False, True, 500, 0, 0], [said(True, True), 0], [said(True, False), 0], [said(True, True), 1],
                   [said(False, True), 1], [False, False]]
    page = page_html()
    advanced = page[page.index('<details id="more">'):page.index('<details id="logs">')]
    assert advanced.count("<details") == advanced.count("</details>") == 1      # beside it, not inside


def test_open_sections_are_remembered(plugin_mod):
    cap, win, reg = opened(plugin_mod)
    first = _wait(win, "init")
    assert (first["advanced"], first["log"]) == (False, False)
    win.kw["on_message"]({"type": "sections", "advanced": False, "log": True})
    cap.active.session.join()
    win.close()
    wait_closed(cap)
    assert json.loads(reg["config"]) == {"view": {"advanced": False, "log": True}}
    for fresh in cap, plugin_mod[0].OrcaNestScript():       # also after a new start of Orca
        win = open_window(fresh, reg)
        again = _wait(win, "init")
        assert (again["advanced"], again["log"]) == (False, True)
        fresh.active.session.join()
        win.close()
        wait_closed(fresh)


@pytest.mark.parametrize("view", [{"size": [1100, 800], "column": 330}, {"advanced": "yes", "log": 1}, None])
def test_settings_of_older_versions_load(plugin_mod, view):
    reg = plugin_mod[1]
    reg["config"] = json.dumps({"params": {"spacing": 1.5}, "view": view})
    cap, win, reg = opened(plugin_mod)
    message = _wait(win, "init")
    assert (message["advanced"], message["log"], message["params"]["spacing"]) == (False, False, 1.5)
    assert message["column"] == (330 if view and "column" in view else 0)
    cap.active.session.join()
    win.close()
    wait_closed(cap)
