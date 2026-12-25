"""The script of the window, run by Node with just enough of a page around it."""

import json
import re
import shutil
import subprocess

import pytest

from orcanest.ui_page import page_html

NODE = shutil.which("node")
PAGE = """
class El {
  constructor(){ Object.assign(this,{children:[],childNodes:[],style:{setProperty(){}},validity:{valid:true},options:[],value:'',textContent:'',
    classList:{toggle(){},add(){},remove(){},contains(){return false}},viewBox:{baseVal:{width:1,height:1}},isConnected:true}); }
  append(...list){ this.children.push(...list); }
  appendChild(el){ this.children.push(el); }
  replaceChildren(...list){ this.children=list; }
  get childElementCount(){ return this.children.length; }
  get lastElementChild(){ const list=this.children; return {remove(){ list.pop(); }}; }
  get firstElementChild(){ return this.first??=Object.assign(new El,{parentNode:this}); }
  get firstChild(){ return this.firstElementChild; }
  setAttribute(){} addEventListener(){} scrollIntoView(){}
  querySelector(){ return new El; } querySelectorAll(){ return []; }
  getBoundingClientRect(){ return {left:0,width:900,height:700}; }
  click(){ if(this.disabled) return; if('checked' in this) this.checked=!this.checked; (this.onchange||this.onclick||this.oninput)(); }
}
const known={}, sent=[];
globalThis.document={getElementById:id=>known[id]??=new El, createElement:()=>new El, createElementNS:()=>new El,
  createTextNode:()=>new El, querySelectorAll:()=>[]};
globalThis.window={orca:{postMessage:m=>sent.push(m),onMessage(){}}};
Object.assign(globalThis,{innerWidth:900,innerHeight:700,setTimeout(){},setInterval(){},clearTimeout(){},clearInterval(){},
  requestAnimationFrame(){},cancelAnimationFrame(){}});
for(const id of ['keep','extras','hold','avoid_supports','avoid_prime_tower']) document.getElementById(id).checked=false;
for(const [id,value] of Object.entries({spacing:2,margin:3,time_limit:120,rotation_step:0})) document.getElementById(id).value=value;
"""
HELP = """
const part=(id,instances,quantity,eligible=true)=>({id,name:id,instances,quantity,eligible,printable:true,support:false,clearance:0});
const load=(...objects)=>onMsg({type:'loaded',objects,max_clearance:50,bed:{},warnings:[],svg:''});
const ticks=()=>rows.map(r=>r.check.checked?Number(r.qty.value):0);
"""


def run(script, chinese=True):
    if not NODE:
        pytest.skip("needs Node")
    source = re.search(r"<script>(.*)</script>", page_html(chinese), re.DOTALL)[1]
    done = subprocess.run([NODE, "-"], input=f"{PAGE}{source}{HELP}{script}", capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_ticks_say_what_to_add_and_come_back():
    assert run("""
const out=[];
load(part('a',18,9),part('b',4,2),part('c',2,1),part('stuck',1,1,false));
rows[2].check.click(); out.push(ticks());
$('keep').click(); out.push(ticks(),$('start').disabled,$('status').textContent,$('summary').textContent);
rows[0].check.click(); out.push(ticks(),$('start').disabled,request('start').params.keep);
$('keep').click(); out.push(ticks(),request('start').params.keep,$('summary').textContent,sent.some(m=>m.type==='preferences'));
console.log(JSON.stringify(out));
""") == [[9, 2, 0, 0], [0, 0, 0, 0], True, "请勾选要添加的零件", "高级 · 保留当前排列", [1, 0, 0, 0], False, True,
         [9, 2, 0, 0], False, "高级", False]


def test_a_single_part_stays_ticked():
    assert run("""
load(part('a',18,1),part('stuck',1,1,false)); $('keep').click(); const on=ticks(); $('keep').click();
console.log(JSON.stringify([on,ticks()]));
""") == [[1, 0], [1, 0]]


@pytest.mark.parametrize("chinese, texts", [
    (True, ["保留 24 + 新增 8 = 32 件", "2 套 · 保留 24 + 新增 6 = 30 件", "没有找到能再放一套的空位", "2 件"]),
    (False, ["24 kept + 8 added = 32 parts", "2 sets · 24 kept + 6 added = 30 parts", "No room found for more", "2 parts"]),
])
def test_count_tells_kept_from_added(chinese, texts):
    out = run("""
const out=[], pose=index=>[0,0,0,index];
const result=(ids,poses,kept)=>{ onMsg({type:'preview',ids,turned:ids.map(()=>false),kept,limit:5,svg:''});
  onMsg({type:'result',valid:true,count:poses.length,min_gap:2,min_edge:3,elapsed:1,poses}); return $('count').textContent; };
load(part('a',20,5),part('b',4,1));
$('keep').click(); rows[0].check.click();
out.push(result(['a'],Array(8).fill(pose(0)),24),rows.map(r=>r.total.textContent),$('apply').hidden);
rows[1].check.click(); rows[1].qty.value=2; $('copies').children=[];
out.push(result(['a','b'],[0,0,1,1,1,1].map(pose),24),rows.map(r=>r.total.textContent));
result(['a','b'],[],24); out.push($('status').textContent,$('apply').hidden);
$('keep').click(); rows[1].check.click(); rows[0].qty.value=1;
out.push(result(['a'],[pose(0),pose(0)],0),rows.map(r=>r.total.textContent));
console.log(JSON.stringify(out));
""", chinese)
    assert out == [texts[0], [28, 4], False, texts[1], [22, 8], texts[2], True, texts[3], [2, 4]]


def test_a_restored_result_turns_the_switch_on():
    assert run("""
load(part('a',18,9),part('b',4,2));
onMsg({type:'restore',recipe:{b:3},params:{keep:true,spacing:2,clearances:{}}});
const on=[$('keep').checked,ticks()]; $('keep').click();
console.log(JSON.stringify([...on,ticks()]));
""") == [True, [0, 3], [9, 2]]
