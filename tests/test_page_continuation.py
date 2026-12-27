"""Run the actual embedded page under a deterministic browser clock."""

from test_page import run


CLOCK = """
let now=0,serial=0;const scheduled=new Map;
globalThis.performance={now:()=>now};
globalThis.setTimeout=(fn,ms)=>{const id=++serial;scheduled.set(id,{fn,at:now+ms});return id};
globalThis.setInterval=(fn,ms)=>{const id=++serial;scheduled.set(id,{fn,at:now+ms,ms});return id};
globalThis.clearTimeout=globalThis.clearInterval=id=>scheduled.delete(id);
function advance(ms){
  const target=now+ms;
  for(;;){
    const first=[...scheduled].filter(([id,t])=>t.at<=target).sort((a,b)=>a[1].at-b[1].at)[0];
    if(!first) break;
    const [id,t]=first;now=t.at;if(t.ms)t.at+=t.ms;else scheduled.delete(id);t.fn();
  }
  now=target;
}
const poses=n=>Array.from({length:n},(_,i)=>[10+i*10,20,0,0]);
const preview=(extra={})=>onMsg({type:'preview',run,svg:'',ids:['a'],turned:[false],kept:0,limit:5,
  poses:[],elapsed:0,last_improved:0,...extra});
const finish=(n,extra={})=>{onMsg({type:'result',run,valid:true,count:n,sets:n,poses:poses(n),elapsed:2,min_gap:2,min_edge:3,...extra});
  onMsg({type:'status',run,state:'idle',continuable:true,text:'Done'});};
"""


def test_preview_timer_and_logs_render_at_most_once_each_second():
    out = run(CLOCK + r"""
load(part('a',1,1));$('start').click();preview();
const draws=[],logs=[],oldDraw=draw,oldLog=addLog;
draw=p=>{draws.push([now,p.length]);oldDraw(p)};
addLog=line=>{logs.push([now,line]);oldLog(line)};
for(let i=1;i<=20;i++){onMsg({type:'progress',run,poses:poses(i),last_improved:.9});onMsg({type:'log',run,line:String(i)});}
const before=[draws.length,logs.length];advance(999);const under=[draws.length,logs.length];advance(1);
const first=[draws.length,draws[0],logs.length,logs[0][1].split('\n').length];
onMsg({type:'progress',run,poses:poses(21),last_improved:1.2});advance(999);const still=draws.length;advance(1);
finish(22);advance(10000);
console.log(JSON.stringify([before,under,first,still,draws,logs.length]));
""")
    assert out == [[0, 0], [0, 0], [1, [1000, 20], 1, 20], 1,
                   [[1000, 20], [2000, 21], [2000, 22]], 1]


def test_equal_count_does_not_reset_the_improvement_clock():
    out = run(CLOCK + """
load(part('a',1,1));$('start').click();preview();
const looking=$('status').textContent;
onMsg({type:'progress',run,poses:poses(2),last_improved:.9});advance(1000);
onMsg({type:'progress',run,poses:poses(2),last_improved:2.9});advance(2000);
console.log(JSON.stringify([looking,lastImproved,$('status').textContent]));
""")
    assert "寻找中" in out[0] and out[1] == .9
    assert "上次提升 2 秒前" in out[2] and "\n" not in out[2]


def test_duration_edit_preserves_result_and_continue_excludes_pause():
    out = run(CLOCK + """
load(part('a',1,1));$('start').click();preview();finish(2,{elapsed:2,last_improved:.5});
const label=$('start').textContent;
$('time_limit').value=7;$('time_limit').oninput();
const edit=[haveResult,$('apply').hidden,sent.filter(m=>m.type==='discard').length];
advance(100000);$('start').click();const asked=sent.filter(m=>m.type==='start').at(-1);
preview({limit:7,elapsed:2,last_improved:.5,poses:poses(2),improved:true});advance(1000);
console.log(JSON.stringify([label,edit,asked.params.time_limit,$('status').textContent,$('roundTime').textContent]));
""")
    assert out[:3] == ["继续优化", [True, False, 0], 7]
    assert out[3:] == ["上次提升 2 秒前", "1/7 秒"]


def test_old_results_and_old_copy_timers_cannot_affect_new_run():
    assert run(CLOCK + """
load(part('a',1,1));$('start').click();const old=run;
onMsg({type:'copy',run});$('stop').click();advance(200);
onMsg({type:'status',run,state:'idle',continuable:true,text:'Stopped'});
$('start').click();preview();
onMsg({type:'result',run:old,valid:true,count:99,poses:poses(99)});
advance(1000);
console.log(JSON.stringify([sent.filter(m=>m.type==='copy').length,haveResult,busy,bestCount]));
""") == [0, False, True, 0]


def test_constraint_edit_changes_the_button_to_optimize_again():
    assert run(CLOCK + """
load(part('a',1,1));$('start').click();preview();finish(2);
$('spacing').value=4;$('spacing').oninput();
console.log(JSON.stringify([$('start').textContent,haveResult,continuable,sent.some(m=>m.type==='discard')]));
""") == ["重新优化", False, False, True]


def test_support_rotation_hint_tracks_actual_selection_and_rotation_rules():
    assert run(CLOCK + """
load(Object.assign(part('a',1,1),{support:true}),part('b',1,1));
const out=[$('rotationHint').hidden,$('rotationHint').textContent];
$('hold').checked=true;$('hold').oninput();out.push($('rotationHint').textContent);
$('hold').checked=false;$('rotation_step').value=180;$('rotation_step').oninput();out.push($('rotationHint').textContent);
rows[0].check.click();out.push($('rotationHint').hidden);
console.log(JSON.stringify(out));
""") == [False, "带支撑的零件仅按 90° 的倍数旋转", "带支撑的零件保持当前方向", "带支撑的零件仅转 0° 或 180°", True]


def test_zero_and_invalid_baselines_have_no_percentage():
    out = run(CLOCK + """
load(part('a',1,1));$('start').click();
preview({baseline:{count:0,sets:0,valid:true,fixed_valid:true}});finish(2);const zero=$('comparison').textContent;
$('start').click();preview({baseline:{count:1,sets:1,valid:false,fixed_valid:true}});finish(2);
console.log(JSON.stringify([zero,$('comparison').textContent]));
""")
    assert all("%" not in s for s in out) and "不符合当前约束" in out[1]
    assert "净增加 +2 件" in out[0] and "净增加 +1 件" in out[1]


def test_kept_compound_objects_are_not_added_to_part_count():
    out = run(CLOCK + """
load(part('a',2,1));$('keep').click();$('start').click();
preview({kept:2,baseline:{count:2,valid:true,fixed_valid:true,kept_objects:true,objects:false}});finish(3);
console.log(JSON.stringify([$('count').textContent,$('comparison').textContent,$('was').textContent]));
""")
    assert out[0] == "新增 3 件" and "保留 2 个排版对象" in out[1] and out[2] == "（保留 2 个排版对象）"
    assert "5 件" not in out[1]


def test_unbalanced_original_uses_its_actual_complete_set_count():
    out = run(CLOCK + """
load(part('a',10,1),part('b',1,2));$('start').click();
preview({ids:['a','b'],turned:[false,false],baseline:{count:11,sets:0,valid:false,fixed_valid:true}});
finish(3,{poses:[[10,20,0,0],[30,20,0,1],[50,20,0,1]]});
console.log(JSON.stringify($('comparison').textContent));
""")
    assert "基线：0 完整套 · 11 件" in out and "3 完整套" not in out
