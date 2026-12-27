"""User-facing progress, elapsed-time semantics and bounded window logs."""
import pytest

from test_page import run
from test_page_continuation import CLOCK
from test_plugin import plugin_mod  # noqa: F401
from page_window import PageWindow


VIEW = """
const view=()=>({count:$('count').textContent,was:$('was').textContent,wasClass:$('was').className,
  round:$('roundTime').textContent,roundHidden:$('roundTime').hidden,status:$('status').textContent,advice:$('advice').textContent,statusTitle:$('status').title,
  details:$('count').title,warning:$('resultWarning').textContent,haveResult});
const base={count:18,sets:18,counts:[18],valid:true,fixed_valid:true};
"""


@pytest.mark.parametrize("chinese", [False, True])
@pytest.mark.parametrize("age", [0, 59, 60, 119, 311])
def test_reference_progress_and_whole_minute_age(chinese, age):
    state = run(CLOCK + VIEW + f"""
load(part('a',18,1));$('time_limit').value=60;$('start').click();
preview({{limit:60,baseline:base,poses:poses(30),elapsed:{age},last_improved:21,improved:true}});
advance(21000);console.log(JSON.stringify(view()));
""", chinese)
    assert state["count"] == ("30 件" if chinese else "30 parts")
    assert state["was"] == ("（原 18 件）" if chinese else "(was 18)")
    assert state["round"] == ("21/60 秒" if chinese else "21/60 s")
    duration, english = {0: ("刚刚", "just now"), 59: ("50 秒前", "50 s ago"), 60: ("1 分钟前", "1 min ago"),
                         119: ("1 分钟前", "1 min ago"), 311: ("5 分钟前", "5 min ago")}[age]
    assert state["status"] == (f"上次提升 {duration}" if chinese else f"Last find {english}")
    assert not any(word in state["count"] + state["was"] + state["status"] for word in ("+12", "%", "total", "Optimizing", "累计"))
    assert "+12" in state["details"] and "+66.7%" in state["details"]


@pytest.mark.parametrize("chinese", [False, True])
def test_first_find_and_unchanged_seed_have_distinct_natural_status(chinese):
    out = run(CLOCK + VIEW + """
load(part('a',18,1));$('start').click();preview({baseline:base});
const first=view();preview({baseline:base,poses:poses(18),improved:false});advance(10000);
console.log(JSON.stringify([first,view()]));
""", chinese)
    assert out[0]["count"] == "—"
    assert out[0]["status"] == ("寻找中…" if chinese else "Finding a layout…")
    assert out[1]["status"] == ("暂未找到更好方案" if chinese else "Nothing better yet")


def test_pause_and_wait_are_excluded_but_round_clock_restarts():
    out = run(CLOCK + VIEW + """
load(part('a',18,1));$('time_limit').value=60;$('start').click();
preview({baseline:base,poses:poses(30),elapsed:300,last_improved:10,improved:true});
finish(30,{baseline:base,elapsed:321,last_improved:10,improved:true});const done=view();
advance(100000);$('start').click();onMsg({type:'status',run,state:'busy',phase:'wait',text:'等待上轮收尾'});
advance(9500);const waiting=view();
preview({limit:60,baseline:base,poses:poses(30),elapsed:321,last_improved:10,improved:true});advance(1000);
console.log(JSON.stringify([done,waiting,view()]));
""")
    assert out[0]["roundHidden"] and "提升" not in out[0]["status"] and "有效求解" not in out[0]["status"]
    assert out[1]["status"] == "等待上轮收尾 · 9 秒" and out[1]["roundHidden"]
    assert out[2]["round"] == "1/60 秒" and out[2]["status"] == "上次提升 5 分钟前"


@pytest.mark.parametrize("chinese", [False, True])
def test_kit_main_line_uses_only_sets_and_original_sets(chinese):
    state = run(CLOCK + VIEW + """
load(part('a',18,1),part('b',36,2));$('start').click();
preview({ids:['a','b'],turned:[false,false],baseline:{...base,count:54,counts:[18,36]},
  poses:poses(90).map((p,i)=>[...p.slice(0,3),i%3?1:0]),improved:true});
console.log(JSON.stringify(view()));
""", chinese)
    assert state["count"] == ("30 套" if chinese else "30 sets")
    assert state["was"] == ("（原 18 套）" if chinese else "(was 18)")
    assert "90" not in state["count"] and "90" in state["details"]


@pytest.mark.parametrize("chinese", [False, True])
def test_fill_emphasizes_additions_without_guessing_retained_body_count(chinese):
    state = run(CLOCK + VIEW + """
load(part('a',18,1));$('keep').click();$('start').click();
preview({kept:18,baseline:{...base,kept_objects:true},poses:poses(30),improved:true});
console.log(JSON.stringify(view()));
""", chinese)
    assert state["count"] == ("新增 30 件" if chinese else "Added 30 parts")
    assert state["was"] == ("（保留 18 个排版对象）" if chinese else "(18 objects kept)")
    assert "48" not in state["count"] + state["was"] + state["details"]


def test_final_details_and_complete_multiline_safety_messages_remain_available():
    out = run(CLOCK + VIEW + r"""
load(part('a',18,1));$('start').click();preview({baseline:base});
const warning='Support of a long model touches the bed edge. '+('check every side; '.repeat(25))+'\nSecond warning, complete.';
finish(30,{baseline:base,details:'30 qualified parts, was 18; +12 parts (+66.7%)',cap:warning});const done=view();
onMsg({type:'error',run,message:'Full native error\n'+('geometry detail '.repeat(60))+'END\nWhat to do',retain:true});
console.log(JSON.stringify([done,view()]));
""", False)
    assert out[0]["count"] == "30 parts" and out[0]["was"] == "(was 18)"
    assert "+66.7%" in out[0]["details"] and out[0]["roundHidden"]
    assert out[0]["status"] == "Done" and "placed in this round: smallest spacing 2 mm, smallest margin 3 mm" in out[0]["details"]
    assert out[0]["warning"].endswith("Second warning, complete.") and "\n" in out[0]["warning"]
    assert "\n" in out[1]["status"] and "END" in out[1]["status"] and out[1]["haveResult"]
    assert out[1]["advice"] == "What to do\nThe best layout so far is kept."
    assert out[0]["statusTitle"].startswith("Only the parts placed in this round")


@pytest.mark.parametrize("chinese", [False, True])
def test_window_log_filters_only_known_details_and_keeps_full_errors(chinese):
    from orcanest.i18n import chinese as locale
    from orcanest.userlog import visible
    token = locale.set(chinese)
    try:
        for text in ("  1.0s Trying 31 parts · bed free (2.0s)", "  1.1s Best so far · 30 parts (bed free)",
                     "  2.0s 尝试 31 件 · strip X quarter (3.0s)", "数量上限 300 件",
                     "  1.1s 31 parts found, 30 of them pass the exact check (bed)",
                     "  1.1s 找到 31 件，精确校验后保留 30 件 (bed)"):
            assert visible(text) is None
        detail = "ORIGINAL START\n" + "geometry detail " * 100 + "ORIGINAL END"
        assert visible("  2.0s solver error: " + detail).endswith(detail)
        assert visible("Warning: an unrecognized actionable warning\nFULL END").endswith("\nFULL END")
    finally:
        locale.reset(token)


def test_real_page_burst_has_bounded_logs_and_all_detail_is_still_debugged(plugin_mod, monkeypatch, caplog):
    from orcanest.nesting import Nester
    from orcanest.project3mf import Placement
    caplog.set_level("DEBUG", logger="orcanest.solver")
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    def burst(solver):
        for i in range(200):
            solver._note(f"Trying {20+i} parts · bed free (0.1s)")
        for count in range(2, 9):
            solver._improve([Placement(0, 20 + i * 20, 20) for i in range(count)], "burst")
        solver._note("Warning: full actionable detail\n" + "context " * 80 + "END")
    monkeypatch.setattr(Nester, "_search", burst)
    pkg, reg = plugin_mod
    with PageWindow(pkg, reg) as page:
        page.action("$('start').click()")
        page.settle()
        assert page.session.result.count == 8 and page.session.result.report.ok
        lines = [line for message in page.win.posted if message["type"] == "log" for line in message["line"].splitlines()]
        assert len(lines) <= 5 and sum("耗时 ·" in line for line in lines) == 1
        assert not any("Trying " in line or "当前最佳" in line for line in lines)
        assert any(line.endswith("END") for line in lines)
        assert "Trying 219 parts" in caplog.text and "当前最佳 8 件" in caplog.text
        assert any("Trying 219 parts" in line for line in page.session.result.log)


def test_qualified_seed_never_claims_a_find_even_after_continue_or_restore(plugin_mod, monkeypatch):
    from orcanest.nesting import Nester
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: None)
    pkg, reg = plugin_mod
    with PageWindow(pkg, reg) as first:
        for _ in range(2):
            first.action("$('start').click()")
            first.settle()
            assert first.session.result.count == 1 and not first.session.found_better
        cap = first.cap
    with PageWindow(pkg, reg, cap) as restored:
        assert restored.state["haveResult"] and not restored.session.found_better
        restored.action("$('apply').click()")
        assert not restored.win.open


def test_native_geometry_error_keeps_the_beginning_and_end_of_long_messages(monkeypatch):
    from shapely.geometry import box
    from orcanest.nesting import Nester, NestParams
    from orcanest.userlog import visible
    detail = "IMPORTANT ORIGINAL START\n" + "geometry " * 100 + "ORIGINAL END"
    solver = Nester(box(-4, -4, 4, 4), box(0, 0, 100, 100), NestParams(time_limit=1))
    def fail(*args, **kwargs):
        raise RuntimeError(detail)
    monkeypatch.setattr(solver, "_builder", fail)
    solver.knapsack(.1, solver.ways[0])
    assert detail in solver.log[-1] and visible(solver.log[-1]).endswith(detail)


def test_model_names_in_actionable_notes_cannot_be_filtered_as_search_details(plugin_mod, monkeypatch):
    from orcanest.nesting import Nester
    from orcanest.session import Session
    note = "Trying this named object · Its support reaches the edge.\nComplete warning."
    monkeypatch.setattr(Session, "_clipped", lambda *args: [note])
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", lambda self: None)
    pkg, reg = plugin_mod
    with PageWindow(pkg, reg) as page:
        page.action("$('start').click()")
        page.settle()
        assert any(note in m["line"] for m in page.win.posted if m["type"] == "log")
        assert note in page.state["warning"]


def _log(page):
    return [line for m in page.win.posted if m["type"] == "log" for line in m["line"].splitlines()]


def _search(monkeypatch, search):
    from orcanest.nesting import Nester
    monkeypatch.setattr(Nester, "_prefer_improvement", lambda self: None)
    monkeypatch.setattr(Nester, "_search", search)


@pytest.mark.parametrize("fails", [False, True])
def test_a_repeated_solver_warning_appears_once_with_its_count(plugin_mod, monkeypatch, fails):
    def search(solver):
        for i in range(30):
            solver._note(f"solver error: TopologyException at {i}.5 {-i}e-05\nnative detail")
        solver._note("instance error: another one")
        if fails:
            raise RuntimeError("controlled failure")
    _search(monkeypatch, search)
    with PageWindow(*plugin_mod) as page:
        for _ in range(2):      # each search counts on its own
            page.win.posted.clear()
            page.index = 0
            page.action("$('start').click()")
            page.settle()
            log = _log(page)
            assert sum("求解器警告：TopologyException" in line for line in log) == 2
            assert log.count("native detail") == 1 and log.count("几何警告：another one") == 1
            assert sum(line.startswith("共出现 30 次：求解器警告") for line in log) == 1
            assert not any("共出现 1 次" in line for line in log)
            assert sum("controlled failure" in line for line in page.state["logs"]) == (_ + 1 if fails else 0)


@pytest.mark.parametrize("found", [False, True])
def test_the_log_says_when_the_exact_check_kept_nothing(plugin_mod, monkeypatch, found):
    from orcanest.project3mf import Placement
    pkg, reg = plugin_mod
    from test_keep import add_copy
    add_copy(reg, 101, 100, 0)      # on top of the other one, so the plate as it is does not count either
    _search(monkeypatch, lambda solver: solver._improve([Placement(0, -50, -50)], "outside") if found else None)
    with PageWindow(pkg, reg) as page:
        page.action("$('start').click()")
        page.settle()
        assert page.session.result.count == 0 and page.state["count"] == "未找到可用布局"
        assert sum("都没有通过精确校验" in line for line in _log(page)) == found


def test_the_first_line_names_the_version_also_before_supports_are_read(plugin_mod, monkeypatch):
    from orcanest import __version__
    _search(monkeypatch, lambda solver: None)
    with PageWindow(*plugin_mod) as page:
        page.action("$('time_limit').value=7;$('start').click()")
        page.settle()
        assert _log(page)[0] == f"OrcaNest {__version__} · 开始搜索 · 本轮最多 7 秒"
        page.win.posted.clear()
        page.index = 0
        page.action("$('start').click()")
        page.settle()
        assert _log(page)[0] == f"OrcaNest {__version__} · 继续搜索 · 本轮最多 7 秒"


def test_warnings_in_the_window_are_in_the_log_once(plugin_mod, monkeypatch):
    from orcanest.project3mf import Placement
    from test_keep import add_copy
    from test_plugin import add_model
    pkg, reg = plugin_mod
    add_copy(reg, 101, 100, 0)
    add_copy(reg, 30, 200, 0)
    lifted = reg["instances"][-1].matrix()
    lifted[2, 3] += 4
    reg["instances"][-1].matrix = lifted.copy
    reg["instances"][-1].offset = lambda: lifted[:3, 3]
    reg["items"][-1]["offset"][2] = float(lifted[2, 3])
    add_model(pkg, reg, 7, "clip", 8, 8, [(150, 150)])
    add_model(pkg, reg, 8, "stays", 8, 8, [(200, 200), (201, 200)])
    _search(monkeypatch, lambda solver: solver._improve([Placement(0, 30, 30), Placement(0, 60, 30, 1)], "test"))
    with PageWindow(pkg, reg) as page:
        page.action("rows[2].check.click();$('ones').click();$('start').click()")
        page.settle()
        log, shown = _log(page), page.state["warning"].splitlines()
        assert page.session.result.count == 2 and shown[0].startswith("未勾选的零件有") and "square：3 → 1" in shown
        assert "square" in page.state["poseWarning"]
        for text in (shown[0], page.state["poseWarning"], "减件对象：square：3 → 1", "原来的排列不符合现在的设置"):
            assert log.count(text) == 1, (text, log)
