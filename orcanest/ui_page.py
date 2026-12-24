"""Embedded WebView for current-plate nesting."""

import re

_TEMPLATE = r"""<!doctype html>
<html lang="[[en|zh-CN]]"><head><meta charset="utf-8">
<style>
:root{--bg:var(--orca-bg,#1f2328);--fg:var(--orca-fg,#e6e6e6);--muted:var(--orca-muted,#9ba6af);
--accent:var(--orca-accent,#009688);--accent-fg:var(--orca-accent-fg,#fff);--border:var(--orca-border,#3a3f45);
--bed:color-mix(in srgb,var(--fg) 8%,var(--bg))}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;padding:16px 18px;background:var(--bg);color:var(--fg);font:13px/1.45 var(--orca-font,system-ui,sans-serif);
display:grid;grid-template-columns:410px minmax(0,1fr);gap:20px;height:100vh;grid-template-rows:minmax(0,1fr)}
section{min-width:0;overflow:auto;scrollbar-width:thin}
section:first-child{padding-right:6px}
.row{display:flex;gap:8px;align-items:center;justify-content:space-between;margin:5px 0}
h2{font-size:14px;margin:12px 0 6px}
input,select,button{background:var(--bg);color:inherit;border:1px solid var(--border);border-radius:5px;font:inherit;
padding:5px 8px;min-width:0;accent-color:var(--accent)}
button,select,label:has(input[type=checkbox]){cursor:pointer}
button.primary{background:var(--accent);color:var(--accent-fg);border-color:var(--accent);font-weight:600}
button:disabled,input:disabled{opacity:.45;cursor:default}
button:enabled:hover{border-color:var(--accent);filter:brightness(1.12)}
input[type=checkbox]{margin:0;width:15px;height:15px;flex:none}
.params input,.params select{width:150px}
.params label,.muted{color:var(--muted)}
.muted,small{font-size:12px}
#project{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:600;font-size:16px}
#reset,#estimate,#clear{padding:3px 8px;font-size:12px}
#partList{max-height:204px;overflow:auto;scrollbar-width:thin}
.part{display:grid;grid-template-columns:minmax(0,1fr) 49px 100px 89px;text-align:center;align-items:center;
border-bottom:1px solid var(--border);padding:6px 0;gap:3px}
.head{position:sticky;top:0;background:var(--bg);z-index:1}
.extra{width:100%;padding:3px 4px;text-align:center;font-variant-numeric:tabular-nums}
.extra.review{border-color:#cf8821}
#review,#cap{color:#cf8821;font-size:12px}
#cap{white-space:pre-line}
#ask{border:1px solid #cf8821;border-radius:5px;padding:8px 10px;margin-bottom:5px;overflow-wrap:anywhere}
#ask .row{justify-content:flex-start;margin:7px 0 0}
#legend{display:flex;gap:6px;flex-wrap:wrap;justify-content:space-between;align-items:center}
#inspection.alert{color:color-mix(in srgb,#ff454f 70%,var(--fg));font-weight:600}
.halo{display:inline-block;width:10px;height:10px;margin:0 7px 0 4px;vertical-align:middle;
background:var(--accent);border-radius:2px;box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 26%,transparent)}
.part>:first-child{text-align:left}
.part label{display:flex;align-items:center;gap:6px;min-width:0}
.part label span{overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.tag{flex:none;border:1px solid var(--border);border-radius:4px;padding:0 4px;color:var(--muted);font-size:11px}
.dot{display:inline-block;flex:none;width:11px;height:11px;border-radius:3px;vertical-align:middle;margin-right:3px}
.step{display:flex;justify-content:space-between;gap:2px;align-items:center}
.step button{width:26px;height:26px;padding:0;font-size:16px}
.step input{width:46px;text-align:center;padding:3px 0;appearance:textfield}
.step input::-webkit-inner-spin-button{appearance:none}
input:invalid{border-color:#e57b58}
#recipe,#breakdown,#summary,#warn,#status,#changes{overflow-wrap:anywhere}
#recipe,#breakdown{max-height:74px;overflow:auto}
#recipe{margin:7px 0 0;font-weight:600}
#start{flex:1}
#actions{position:sticky;bottom:0;background:var(--bg);padding:5px 0}
#status{padding:6px 8px;border:1px solid var(--border);border-radius:5px}
#status.err{border-color:#d9534f;color:#ed8266}
#right{display:flex;flex-direction:column;gap:7px}
#right>*{flex:none}
#right>#preview{flex:1 1 auto;min-height:230px;display:grid;grid-template:100% / 100%;place-items:center;
border:1px solid var(--border);border-radius:8px;background:var(--bed);padding:8px;color:var(--muted)}
#preview svg{display:block;min-height:0;min-width:0;width:100%;height:100%!important}
#count{font-size:23px;font-weight:700;color:var(--accent)}
#apply,#applySlice{padding:8px 14px;flex:none}
summary{cursor:pointer}
#changes{max-height:117px;overflow:auto}
#changes .row span:last-child{flex:none}
#log{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;color:var(--muted);height:140px;overflow:auto}
@media(max-width:790px){body{height:auto;grid-template-columns:1fr;grid-template-rows:auto}#right>#preview{height:75vw}}
</style></head><body>
<section>
<div id="project">[[Current project|当前工程]]</div>
<div class="muted" id="bedinfo">[[Reading plate…|正在读取当前盘…]]</div>
<div class="row"><b style="flex:1">[[Plate objects|本盘零件]]</b>
<button id="reset" disabled>[[Set all to 1|每种设置为 1 件]]</button>
<button id="clear" disabled>[[Clear reserves|清零预留]]</button></div>
<div id="partList">
<div class="part head muted"><span>[[Include|参与排版]]</span><span>[[On plate|本盘]]</span><span>[[Per set|每套用量]]</span><span>[[Extra (mm)|额外预留 (mm)]]</span></div>
<div id="rows"></div></div>
<div id="review" hidden>[[Tilt, scale or mirroring changed. Review the highlighted reserves.|姿态、缩放或镜像有变化，请复核橙框中的预留值。]]</div>
<div class="muted">[[Add the reserve on each side of the outline. Part spacing is added on top.|预留沿轮廓向外扩展。两件之间另加模型间距。]]</div>
<div class="row" style="justify-content:flex-start"><button id="estimate" disabled title="[[Raise reserves to at least the outer brim width plus its gap. Larger entries are kept.|按外侧 Brim 宽度加间隙估算，保留更大的手填值。]]">[[Estimate from brim|按 Brim 估算]]</button></div>
<div id="recipe"></div>
<div class="muted">[[Ratios are reduced. Unchecked objects stay put.|默认按本盘最简比例填入。未勾选的零件保持原位。]]<br>[[The first instance on this plate is the template.|每种以本盘首个实例为模板。]]</div>
<h2>[[Layout settings|排版参数]]</h2>
<div class="params">
 <div class="row"><label for="max_count" id="unit">[[Max sets|套数上限]]</label><input type="number" id="max_count" value="60" min="1" max="1000" step="1"></div>
 <div class="row"><label for="spacing">[[Part spacing (mm)|模型间距 (mm)]]</label><input type="number" id="spacing" value="2.0" min="0" max="50" step="any"></div>
 <div class="row"><label for="margin">[[Bed margin (mm)|热床边距 (mm)]]</label><input type="number" id="margin" value="3.0" min="0" max="50" step="any"></div>
 <div class="row"><label for="time_limit">[[Time limit (s)|求解时间上限 (s)]]</label><input type="number" id="time_limit" value="120" min="1" max="3600" step="any"></div>
 <div class="row"><label for="rotation_step" id="rotationLabel">[[Rotation|旋转]]</label><select id="rotation_step">
   <option value="0">[[Free rotation|0–360° 自由旋转]]</option>
   <option value="45">[[45° steps|45° 步进]]</option>
   <option value="90">[[90° steps|90° 步进]]</option>
   <option value="180">[[0° / 180° only|仅 0° / 180°]]</option>
   <option value="360">[[No rotation|禁止旋转]]</option></select></div>
 <div class="row" id="supportRotation" hidden><label for="support_rotation" title="[[Support changes with the rotation. For a diagonal part, turn it by 45° in Orca first.|支撑随角度变化。长零件想斜放，请先在 Orca 里转 45°。]]">[[Rotation with support|有支撑件旋转]]</label><select id="support_rotation">
   <option value="90">[[90° steps|90° 步进]]</option>
   <option value="360">[[No rotation|禁止旋转]]</option></select></div>
</div>
<div class="row" id="supportRow" hidden><label for="avoid_supports">[[Keep clear of real supports|避让实际支撑]]</label><input type="checkbox" id="avoid_supports" checked><span class="muted">[[Sliced in the background|后台切片提取轮廓]]</span></div>
<div class="row"><label for="avoid_prime_tower">[[Avoid prime tower|避让擦料塔]]</label><input type="checkbox" id="avoid_prime_tower"><span class="muted" id="towerHint"></span></div>
<div class="muted">[[Slice the result, so that Orca checks the toolpaths for conflicts.|排好后请切片，由 Orca 核对路径冲突。]]</div>
<div id="actions">
<div id="ask" role="alert" hidden><b id="askNames"></b>[[ · The extra reserve may already include support, which is now kept clear by itself.|的额外预留可能已包含支撑。现在会自动避让实际支撑，两者叠加会多占地方。]]
<div class="row"><button id="askClear">[[Clear these reserves|清零这些预留]]</button><button id="askKeep">[[Keep them on top|保留并叠加]]</button></div></div>
<div class="row">
<button class="primary" id="start" disabled>[[Optimize|开始优化]]</button>
<button id="stop" disabled>[[Stop and keep best|停止并保留最佳]]</button></div>
<div id="status" role="status">[[Reading objects…|正在读取模型…]]</div></div>
<div id="warn" style="color:#cf8821;white-space:pre-line;margin-top:8px"></div>
<details id="logs"><summary class="muted">[[Solver log|求解日志]]</summary><pre id="log">[[Waiting to start…|等待开始优化…]]</pre></details>
</section>
<section id="right">
<div class="row"><b id="title">[[Current layout|当前盘布局]]</b><span id="count">–</span></div>
<div id="preview">[[Preparing plate preview…|正在生成当前盘预览…]]</div>
<div id="legend" class="muted"><span><i class="halo"></i>[[Solid part · Translucent support and reserve|实色为模型 · 半透明为支撑和预留]]</span><span id="inspection" role="status"></span></div>
<div id="breakdown"></div>
<div id="summary" class="muted"></div>
<div id="cap" role="status"></div>
<details id="details" hidden><summary>[[Quantities before and after|应用前后数量]]</summary><div id="changes"></div></details>
<div class="row"><span class="muted">[[Current project only. No auto-save.|仅修改当前工程，不自动保存。]]<br>[[Undo from the notification.|应用后可在通知中一键撤销。]]</span>
<button id="applySlice" disabled style="margin-left:auto">[[Apply and slice|应用并切片]]</button>
<button class="primary" id="apply" disabled>[[Apply to project|应用到当前工程]]</button></div>
</section>
<script>
const $ = id => document.getElementById(id);
const send = m => window.orca && window.orca.postMessage(m);
const fields=['max_count','spacing','margin','time_limit','rotation_step','support_rotation'];
const grey='#88939d', palette=['#39b7a1','#f3ad60','#91a7fa','#e87f9a','#a6c95e','#c798e9'];
let rows=[],original=null,active=[],turned=[],busy=false,haveResult=false,stopping=false,tower=false;
let timer,frame,pending,inspectTimer,revision=0,maxClearance;
function showStatus(text,err=false){ $('status').textContent=text; $('status').className=err?'err':''; }
function addLog(line){
  const log=$('log');
  const follow=log.scrollHeight-log.scrollTop-log.clientHeight<20;
  log.append(document.createTextNode(line+'\n'));
  while(log.childNodes.length>300) log.firstChild.remove();
  if(follow) log.scrollTop=log.scrollHeight;
}
$('logs').ontoggle=()=>{
  if($('logs').open){
    $('log').scrollTop=$('log').scrollHeight;
    $('logs').scrollIntoView({block:'nearest'});
  }
};
function countUp(text){
  clearInterval(timer);
  const start=performance.now();
  const show=()=>{if(!stopping) showStatus(text(Math.floor((performance.now()-start)/1000)))};
  show();
  timer=setInterval(show,1000);
}
function endPreview(){
  clearInterval(timer);
  cancelAnimationFrame(frame);
  pending=null;
}
function make(tag,parent,text){
  const el=document.createElement(tag);
  if(text!==undefined) el.textContent=text;
  parent.append(el);
  return el;
}
function row(o,i){
  const line=make('div',$('rows')); line.className='part';
  const label=make('label',line); label.title=o.name+' · ID '+o.id;
  const check=make('input',label); check.type='checkbox'; check.checked=o.eligible;
  const dot=make('i',label); dot.className='dot';
  make('span',label,o.name);
  if(o.support) make('small',label,'[[Support|支撑]]').className='tag';
  make('span',line,o.instances);
  const step=make('div',line); step.className='step';
  const minus=make('button',step,'−'), qty=make('input',step), plus=make('button',step,'+');
  Object.assign(qty,{type:'number',min:1,max:1000,step:1,value:o.quantity,required:true});
  qty.ariaLabel=o.name+' · [[Per set|每套用量]]';
  minus.ariaLabel='[[Decrease |减少]]'+o.name; plus.ariaLabel='[[Increase |增加]]'+o.name;
  minus.onclick=()=>{qty.stepDown();resetResult()};
  plus.onclick=()=>{qty.stepUp();resetResult()};
  check.onchange=qty.oninput=resetResult;
  const extra=make('input',line);
  Object.assign(extra,{type:'number',className:'extra',min:0,max:maxClearance,step:'any',
                      value:o.printable?o.clearance:0,required:true});
  extra.ariaLabel=o.name+' · [[Extra clearance per side (mm)|单侧额外预留 (mm)]]';
  extra.title=extra.ariaLabel+(o.brim?' · [[Brim estimate |Brim 估算 ]]'+o.brim+' mm':'');
  extra.classList.toggle('review',o.changed_pose && o.printable);
  extra.oninput=()=>editExtras([{id:o.id,extra}]);
  if(!o.eligible) label.title+=' · [[Unavailable. Check printability, mirroring and scale|无法排版，请检查可打印状态、镜像和缩放]]';
  return {...o,check,dot,qty,minus,plus,extra,colour:palette[i]||('hsl('+i*137.51+' 63% 60%)')};
}
const selected=()=>rows.filter(r=>r.check.checked);
const each=()=>selected().reduce((n,r)=>n+Number(r.qty.value),0);
const extraValues=list=>Object.fromEntries(list.filter(r=>r.extra.validity.valid).map(r=>[r.id,Number(r.extra.value)]));
// Reserves entered while real supports are not kept clear may be meant for them.
const askFirst='[[Decide about the reserves above first|请先处理上方提到的预留]]';
const unsure=()=>$('avoid_supports').checked?rows.filter(r=>r.unsure && r.printable && Number(r.extra.value)>0):[];
function editExtras(list){
  for(const r of list) if(r.extra.validity.valid){
    r.extra.classList.remove('review');
    r.unsure=r.support && !$('avoid_supports').checked;
  }
  send({type:'preferences',params:{clearances:extraValues(list)}});
  resetResult();
}
function request(type){
  const params={avoid_prime_tower:$('avoid_prime_tower').checked,avoid_supports:$('avoid_supports').checked,
                clearances:extraValues(rows.filter(r=>r.printable))};
  for(const k of fields) params[k]=$(k).value;
  return {type,params,recipe:Object.fromEntries(selected().map(r=>[r.id,Number(r.qty.value)]))};
}
function refresh(){
  const chosen=selected();
  const valid=chosen.length && chosen.every(r=>r.qty.validity.valid) && rows.every(r=>r.extra.validity.valid) &&
              fields.every(k=>$(k).value!=='' && $(k).validity.valid);
  const ask=unsure();
  $('ask').hidden=busy || !ask.length;
  $('askNames').textContent=ask.map(r=>'[[“|「]]'+r.name+'[[”|」]]').join('[[, |、]]');
  $('start').disabled=busy || !valid || !!ask.length;
  $('reset').disabled=busy || !chosen.length;
  $('clear').disabled=busy || !rows.some(r=>r.printable && (Number(r.extra.value) || !r.extra.validity.valid));
  $('estimate').disabled=busy || !rows.some(r=>r.brim && r.extra.validity.valid && Number(r.extra.value)<r.brim);
  $('review').hidden=!rows.some(r=>r.extra.classList.contains('review'));
  $('stop').disabled=!busy || stopping;
  $('apply').disabled=$('applySlice').disabled=busy || !haveResult || !valid;
  for(const k of fields) $(k).disabled=busy;
  $('avoid_supports').disabled=busy;
  $('avoid_prime_tower').disabled=busy || !tower;
  for(const r of rows){
    r.check.disabled=busy || !r.eligible;
    r.extra.disabled=busy || !r.printable;
    r.qty.disabled=busy || !r.check.checked;
    r.minus.disabled=r.qty.disabled || Number(r.qty.value)<=1;
    r.plus.disabled=r.qty.disabled || Number(r.qty.value)>=1000;
    r.dot.style.background=r.check.checked?r.colour:grey;
  }
}
const partsText=n=>n+(n===1?'[[ part| 件]]':'[[ parts| 件]]');
function inspection(text='',alert=false){
  $('inspection').textContent=text;
  $('inspection').classList.toggle('alert',alert);
}
function inspectPlate(){
  clearTimeout(inspectTimer);
  revision++;
  original.querySelector('#conflicts').replaceChildren();
  inspection();
  if(busy) return;
  if(!rows.every(r=>r.extra.validity.valid)){
    inspection('[[Enter a reserve of 0–|预留范围为 0–]]'+maxClearance+' mm',true);
    return;
  }
  if(!['spacing','margin'].every(k=>$(k).value!=='' && $(k).validity.valid)) return;
  inspection('[[Checking gaps…|正在检查间距…]]');
  inspectTimer=setTimeout(()=>send({type:'inspect',revision,params:request('inspect').params}),120);
}
function resetResult(){
  if(haveResult) send({type:'discard'});
  endPreview(); haveResult=stopping=false;
  $('details').hidden=true; $('details').open=false;
  $('summary').textContent=$('breakdown').textContent=$('cap').textContent='';
  const chosen=selected();
  $('unit').textContent=each()===1?'[[Max parts|件数上限]]':'[[Max sets|套数上限]]';
  $('recipe').textContent=!chosen.length?'[[Select at least one object|请至少勾选一个零件]]':
    chosen.some(r=>!r.qty.value || !r.qty.validity.valid)?'[[Enter a whole number from 1 to 1000|每套用量请输入 1–1000 的整数]]':
    each()===1?'[[Single part|按件排版]] · '+chosen[0].name:'[[Per set · |每套含 ]]'+chosen.map(r=>r.name+' × '+r.qty.value).join(' + ');
  if(original){
    if(original.parentNode!==$('preview')) $('preview').replaceChildren(original);
    for(const g of original.querySelectorAll('[data-row]')){
      const r=rows[g.dataset.row],colour=r.check.checked?r.colour:grey;
      g.setAttribute('fill',colour);
      g.setAttribute('stroke',colour);
      const width=r.extra.validity.valid?2*Number(r.extra.value):0;
      g.setAttribute('stroke-width',width);
      g.setAttribute('fill-opacity',width?1:.85);
      g.setAttribute('stroke-opacity','.26');
      g.setAttribute('stroke-linejoin','round');
      g.setAttribute('paint-order','stroke fill');
    }
    const t=original.querySelector('#tower');
    if(t) t.style.display=$('avoid_prime_tower').checked?'':'none';
    $('title').textContent='[[Current layout|当前盘布局]]';
    $('count').textContent=partsText(rows.reduce((n,r)=>n+r.instances,0));
    const fixed=rows.filter(r=>!r.check.checked).reduce((n,r)=>n+r.instances,0);
    $('summary').textContent=fixed?'[[Fixed in gray · |灰色保留 ]]'+partsText(fixed)+' · [[Printable instances are kept clear|排版时避让可打印实例]]':'[[All eligible objects selected|本盘可排版零件已全部勾选]]';
    showStatus(chosen.length?unsure().length?askFirst:'[[Ready to optimize|请开始优化]]':'[[Select at least one object|请至少勾选一个零件]]');
    inspectPlate();
  }
  refresh();
}
function draw(poses){
  const group=$('copies');
  while(group.childElementCount>poses.length) group.lastElementChild.remove();
  poses.forEach(([x,y,angle,index],i)=>{
    let item=group.children[i];
    if(!item){
      item=document.createElementNS('http://www.w3.org/2000/svg','use');
      group.appendChild(item);
    }
    item.setAttribute('href','#part'+(index||'')+(turned[index]?'a'+Math.round(angle)%360:''));
    item.setAttribute('fill',active[index].colour);
    item.setAttribute('color',active[index].colour);
    item.setAttribute('transform','translate('+x+' '+(-y)+') rotate('+(-angle)+')');
  });
  const sets=poses.length/each();
  $('count').textContent=(each()===1?'':sets+(sets===1?'[[ set · | 套 · ]]':'[[ sets · | 套 · ]]'))+partsText(poses.length);
  $('breakdown').replaceChildren();
  for(const r of active){
    const dot=make('i',$('breakdown'));dot.className='dot';dot.style.background=r.colour;
    make('span',$('breakdown'),r.name+' × '+sets*r.qty.value+'　');
  }
  if(haveResult){
    $('details').hidden=false; $('changes').replaceChildren();
    for(const r of rows){
      const line=make('div',$('changes'));line.className='row';
      make('span',line,r.name);
      const diff=sets*r.qty.value-r.instances;
      make('span',line,r.check.checked?r.instances+' → '+partsText(sets*r.qty.value)+' · '+(diff>0?'+':'')+diff:
           partsText(r.instances)+' · [[Fixed|原位保留]]');
    }
  }
}
$('reset').onclick=()=>{for(const r of selected())r.qty.value=1;resetResult()};
$('clear').onclick=()=>{
  const list=rows.filter(r=>r.printable);
  for(const r of list) r.extra.value=0;
  editExtras(list);
};
$('estimate').onclick=()=>{
  const list=rows.filter(r=>r.brim && r.extra.validity.valid && Number(r.extra.value)<r.brim);
  for(const r of list) r.extra.value=r.brim;
  editExtras(list);
  showStatus('[[Raised to outer brim width + gap · |已按外侧 Brim 宽度加间隙提高预留 · ]]'+list.length+'[[ rows| 种零件]]');
};
$('askClear').onclick=()=>{
  const list=unsure();
  for(const r of list) r.extra.value=0;
  editExtras(list);
};
$('askKeep').onclick=()=>editExtras(unsure());
for(const k of [...fields,'avoid_supports','avoid_prime_tower']) $(k).oninput=()=>{
  if(k!=='avoid_prime_tower') send({type:'preferences',params:{[k]:k==='avoid_supports'?$(k).checked:$(k).value}});
  resetResult();
};
$('start').onclick=()=>{
  $('log').replaceChildren();
  addLog('[[Preparing layout…|正在准备排版…]]');
  busy=true;resetResult();showStatus('[[Preparing…|正在准备…]]');send(request('start'));
};
$('stop').onclick=()=>{
  stopping=true;refresh();send({type:'cancel'});
  showStatus($('copies')?'[[Stopping and keeping the best layout…|停止中，正在保留最佳布局…]]':'[[Stopping…|正在停止…]]');
};
function apply(slice){ $('apply').disabled=$('applySlice').disabled=true;send({...request('apply'),slice}); }
$('apply').onclick=()=>apply(false);
$('applySlice').onclick=()=>apply(true);
function onMsg(m){
  if(typeof m==='string') m=JSON.parse(m);
  switch(m.type){
  case 'init':
    $('project').textContent=m.name;
    $('bedinfo').textContent=m.plate;
    for(const k of fields) if(k in m.params) $(k).value=m.params[k];
    $('avoid_supports').checked=m.params.avoid_supports!==false;
    break;
  case 'loaded': {
    $('bedinfo').textContent+=' · '+m.bed.w+' × '+m.bed.h+' mm';
    maxClearance=m.max_clearance;
    rows=m.objects.map(row);
    const supported=rows.some(r=>r.eligible && r.support),plain=rows.some(r=>r.eligible && !r.support);
    $('supportRow').hidden=!rows.some(r=>r.support);
    $('supportRotation').hidden=!supported;
    $('rotation_step').parentNode.hidden=supported && !plain;
    if(supported) $('rotationLabel').textContent='[[Rotation without support|无支撑件旋转]]';
    if(!rows.some(r=>r.brim)) $('estimate').title='[[Requires a specified outer brim width and gap. Enter other types manually.|需要明确的外侧 Brim 宽度与间隙。其他类型请手动填写。]]';
    tower=m.bed.prime_tower; $('avoid_prime_tower').checked=tower && m.avoid_prime_tower;
    $('towerHint').textContent=tower?'[[Plate · |本盘 ]]'+m.filaments.length+(m.filaments.length===1?'[[ filament| 种耗材]]':'[[ filaments| 种耗材]]'):'[[Tower disabled|擦料塔未启用]]';
    $('towerHint').title='[[Estimated filament slots before slicing · |根据切片前的分配估算，耗材槽位 ]]'+m.filaments.join('[[, |、]]');
    $('warn').textContent=m.warnings.map(w=>'⚠ '+w).join('\n');
    $('preview').innerHTML=m.svg; original=$('preview').firstElementChild;
    resetResult(); break;
  }
  case 'inspection':
    if(m.revision!==revision || busy || !original || original.parentNode!==$('preview')) return;
    if(m.error){inspection('[[Could not check gaps|间距检查失败]]',true);addLog(m.error);return}
    original.querySelector('#conflicts').innerHTML=m.svg;
    inspection((m.count?'[[Red · Gaps or margins below target · |红色 · 间距或边距不足 · ]]'+m.count+(m.more?'+':'')+'[[ marks| 处]]':
      '[[Spacing and margins met|间距和边距满足要求]]')+(rows.some(r=>r.support)?'[[ · Support not included|（未计支撑）]]':''),m.count>0);
    return;
  case 'restore':
    for(const k of fields) if(k in m.params) $(k).value=m.params[k];
    $('avoid_prime_tower').checked=!!m.params.avoid_prime_tower;
    $('avoid_supports').checked=m.params.avoid_supports!==false;
    for(const r of rows){
      r.check.checked=r.id in m.recipe;
      if(r.check.checked) r.qty.value=m.recipe[r.id];
      if(r.id in m.params.clearances) r.extra.value=m.params.clearances[r.id];
    }
    resetResult(); break;
  case 'status': busy=m.state==='busy';endPreview();
    showStatus(!busy && unsure().length?askFirst:m.text);
    if(!busy && original?.isConnected) inspectPlate();
    break;
  case 'copy': {
    // Orca stands still while it exports. Paint the notice first.
    const text='[[Exporting a copy of the project. Orca pauses for a few seconds…|正在导出工程副本，Orca 会停顿几秒…]]';
    showStatus(text); addLog(text);
    setTimeout(()=>send({type:'copy'}),100);
    break;
  }
  case 'extract':
    countUp(s=>'[[Slicing in the background for support outlines|正在后台切片，提取支撑轮廓]] · '+s+'[[ s| 秒]]');
    addLog('[[Slicing in the background · Poses |正在后台切片 · 朝向 ]]'+m.count);
    break;
  case 'preview': {
    clearTimeout(inspectTimer);
    active=m.ids.map(id=>rows.find(r=>r.id===id)); turned=m.turned;
    $('preview').innerHTML=m.svg; $('title').textContent='[[Best layout|当前最佳布局]]'; $('count').textContent='–';
    if($('fixed-conflicts')) inspection('[[Red · Fixed parts need attention|红色 · 固定零件仍有冲突]]',true);
    else inspection();
    $('summary').textContent='[[Spacing and margins will be checked after optimization|求解结束后校验间距和边界]]';
    countUp(s=>'[[Optimizing|优化中]] · '+s+' / '+m.limit+'[[ s| 秒]]');
    break;
  }
  case 'log': addLog(m.line);return;
  case 'progress':
    if(!busy || haveResult) return;
    if(!pending) frame=requestAnimationFrame(()=>{draw(pending);pending=null});
    pending=m.poses;
    return;
  case 'result':
    endPreview(); haveResult=m.valid && m.count>0;draw(m.poses);
    $('summary').textContent=(haveResult?'[[Placed parts validated|已排零件校验通过]]':'[[No valid layout|无可用布局]]')+' · [[Min net gap |最小净间距 ]]'+(m.min_gap??'–')+' mm · [[Min net margin |最小净边距 ]]'+(m.min_edge??'–')+' mm · '+m.elapsed+'[[ s| 秒]]';
    $('cap').textContent=m.cap;
    break;
  case 'error':
    addLog(m.message);endPreview();busy=haveResult=false;showStatus(m.message,true);
    if(original?.isConnected) inspectPlate();
    break;
  }
  refresh();
}
if(window.orca){ window.orca.onMessage(onMsg); send({type:'ready'}); }
refresh();
</script></body></html>
"""


def page_html(chinese: bool = False) -> str:
    """Resolve static English/Chinese labels before inserting any project data."""
    return re.sub(r"\[\[([^|\]]+)\|([^\]]+)\]\]", lambda m: m[2 if chinese else 1], _TEMPLATE)
