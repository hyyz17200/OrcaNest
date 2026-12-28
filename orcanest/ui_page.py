"""Embedded WebView for current-plate nesting."""

import re

# Orca appends its own element styles to every plugin page, such as filled buttons.
# The rules below start with #app, so that they win.
_TEMPLATE = r"""<!doctype html>
<html lang="[[en|zh-CN]]"><head><meta charset="utf-8">
<style>
:root{--bg:var(--orca-bg,#2b2b2b);--fg:var(--orca-fg,#fafafa);--accent:var(--orca-accent,#009688);--accent-fg:var(--orca-accent-fg,#fff);
--quiet:color-mix(in srgb,var(--fg) 62%,var(--bg));--line:color-mix(in srgb,var(--fg) 13%,var(--bg));
--field:color-mix(in srgb,var(--fg) 7%,var(--bg));--hover:color-mix(in srgb,var(--fg) 14%,var(--bg));
/* Mixed with the text colour, so they stay readable on any background, also without a declared colour scheme. */
--alert:#e5484d;--warn:color-mix(in srgb,#d97a00 65%,var(--fg));--error:color-mix(in srgb,#e5484d 60%,var(--fg));--live:var(--accent);--live:light-dark(var(--accent),#24b3a1)}
*{box-sizing:border-box}
[hidden]{display:none!important}
html,body{height:100%}
body{margin:0;overflow:hidden}
#app{height:100%;display:grid;grid-template:minmax(0,1fr)/var(--side,300px) minmax(0,var(--stage,1fr));justify-content:center;gap:20px;padding:16px;
background:var(--bg);color:var(--fg);font:13px/1.4 var(--orca-font,system-ui,sans-serif)}
#app button,#app input,#app select{font:inherit;color:inherit;border:1px solid transparent;border-radius:6px;background:var(--field);
padding:0 9px;height:30px;min-width:0;margin:0;accent-color:var(--accent)}
#app button{cursor:pointer;white-space:nowrap}
#app button:enabled:hover,#app select:enabled:hover,#app input:enabled:hover{background:var(--hover);filter:none}
#app button.primary{background:var(--accent);color:var(--accent-fg);font-weight:600}
#app button.primary:enabled:hover{background:var(--accent);filter:brightness(1.15)}
#app :is(button,input,select,summary):focus-visible{outline:2px solid var(--live);outline-offset:1px}
#app :disabled{opacity:.45;cursor:default}
#app input[type=number]{appearance:textfield;font-variant-numeric:tabular-nums}
#app input[type=number]::-webkit-inner-spin-button{appearance:none}
#app input:invalid{border-color:var(--alert)}
#app input[type=checkbox]{width:16px;height:16px;padding:0;flex:none;cursor:pointer}
#app button.link{background:none;padding:0;height:auto;color:var(--quiet);text-decoration:underline;text-underline-offset:3px}
#app button.link:enabled:hover{color:var(--fg)}

#side{display:flex;flex-direction:column;min-width:0;min-height:0}
#side>*{flex:none}
#side>#setup{flex:0 1 auto;min-height:0}
/* The settings above give way first. In here only long details scroll. */
#side>#feedback{flex:0 0 auto;max-height:calc(100% - 140px);display:flex;flex-direction:column;margin-bottom:12px}
#feedback>*{flex:none}
#feedback>#details{flex:0 1 auto;min-height:0;max-height:30vh;overflow:auto;scrollbar-width:thin}
#setup{overflow:auto;scrollbar-width:thin;display:flex;flex-direction:column;gap:16px;margin:-4px -4px 0;padding:4px 4px 12px}
#setup>*{flex:none}
#setup>#rows{flex:0 1 auto;min-height:calc(25px + 36px*min(var(--rows,1),4.5));overflow:auto;scrollbar-width:thin}
#rows{display:grid;grid-template-columns:minmax(0,1fr) auto auto auto;align-items:center}
#rows.flat{width:max-content;grid-template-columns:max-content auto auto auto}
.part{display:contents}
.part>*{height:36px;display:flex;align-items:center;border-top:1px solid var(--line)}
.head>*{height:25px;border:0;color:var(--quiet);font-size:12px;justify-content:center;position:sticky;top:0;background:var(--bg);box-shadow:1px 0 var(--bg);z-index:1;padding-bottom:6px}
.head .name{justify-content:flex-start;cursor:default}
.part .total{justify-content:flex-end}
.name{grid-column:1}
.set{grid-column:2}
.reserve{grid-column:3}
.total{grid-column:4}
.part .name{gap:9px;min-width:0;padding-right:8px;cursor:pointer}
.part label span{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere;line-height:1.2}
.off .name span{color:var(--quiet)}
/* The box is the part's colour in the preview, also while a search runs. */
#app .part .name input{appearance:none;display:grid;place-items:center;border:1.5px solid color-mix(in srgb,var(--fg) 45%,var(--bg));border-radius:4px;background:none}
#app .part .name input:checked{background:var(--part);border-color:var(--part)}
#app .part .name input:checked::after{content:"";width:9px;height:5px;margin-top:-3px;border:solid #1d2125;border-width:0 0 2px 2px;transform:rotate(-45deg)}
#app .part .name input:disabled{opacity:1}
#app .stuck .name{opacity:.45;cursor:default}
.tag{flex:none;margin-left:-2px;border-radius:4px;padding:0 5px;background:var(--field);color:var(--quiet);font-size:11px;line-height:17px}
.set{justify-content:center;min-width:76px}
.step{display:flex;border-radius:6px;background:var(--field)}
#app .step>*{height:26px;background:none;padding:0;width:24px;text-align:center}
#app .step input{width:28px}
#app .step button:enabled:hover{background:var(--hover)}
.total{min-width:36px;font-variant-numeric:tabular-nums}
.total.new{font-weight:600}
.scrolls .total{padding-right:7px}
#app:not(.extras) .reserve{display:none}
.reserve{padding-left:6px}
#app .reserve input{width:46px;height:26px;text-align:center;padding:0 4px}
#app .reserve input.review{border-color:var(--warn)}
#app:not(.kits) .set{display:none}
#tools{display:flex;gap:14px;justify-content:flex-end;font-size:12px;margin-top:-8px}
.note{border-left:3px solid var(--warn);padding:1px 0 1px 10px;font-size:12px;overflow-wrap:anywhere;white-space:pre-line}
.note p{margin:0}
.note div{display:flex;gap:14px;margin-top:5px}
#fields{display:grid;grid-template-columns:auto minmax(0,1fr) auto minmax(0,1fr);gap:8px 10px;align-items:center}
#fields label:nth-of-type(even){padding-left:4px}
.unit{position:relative;display:block}
#app .unit input{width:100%;padding-right:34px}
.unit i{position:absolute;right:9px;top:0;line-height:30px;font-style:normal;font-size:12px;color:var(--quiet);pointer-events:none}
#app #fields select{width:100%;padding:0 2px 0 5px}
summary{cursor:pointer;color:var(--quiet);user-select:none;border-radius:4px}
#more>div{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:10px;align-items:center;padding-top:10px}
#more .unit{width:88px}
#more input[type=checkbox]{justify-self:end}
#log{margin:8px 0 0;height:clamp(96px,30vh,420px);overflow:auto;scrollbar-width:thin;white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.5 var(--orca-font,system-ui,sans-serif);color:var(--quiet)}

#line{height:3px;border-radius:2px;background:var(--line);overflow:hidden}
#line i{display:block;height:100%;width:0;background:var(--live)}
#line.wait i{width:30%;animation:wait 1.4s ease-in-out infinite alternate}
@keyframes wait{to{transform:translateX(233%)}}
@media(prefers-reduced-motion:reduce){#line.wait i{animation:none}}
#headline{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:baseline;gap:0 8px;margin-top:12px;font-variant-numeric:tabular-nums}
#quantity{min-width:0;display:flex;flex-wrap:wrap;align-items:baseline;gap:0 5px;line-height:1.35}
#count{font-size:18px;font-weight:600;max-width:100%;overflow-wrap:anywhere}
#was{font-size:12px;font-weight:400;color:var(--quiet);overflow-wrap:anywhere}
#was.fewer{color:var(--warn)}
#roundTime{font-size:12px;font-weight:400;color:var(--quiet);white-space:nowrap;text-align:right}
#comparison,#rotationHint{font-size:12px;color:var(--quiet);white-space:pre-line;overflow-wrap:anywhere}
#comparison{margin-top:4px}
#rotationHint{grid-column:1/-1}
#status{font-size:12px;color:var(--quiet);white-space:pre-line;overflow-wrap:anywhere;margin-top:2px}
#status.margin{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#advice{font-size:12px;margin-top:4px;white-space:pre-line;overflow-wrap:anywhere}
#resultWarning,#poseWarning{font-size:12px;color:var(--warn);margin-top:4px;overflow-wrap:anywhere;white-space:pre-line}
#status.err{color:var(--error);max-height:40vh;overflow:auto;scrollbar-width:thin}
#actions{display:grid;grid-template-columns:1fr 1fr;gap:8px}
#app #actions button{height:34px}
#start,#stop{grid-column:1/-1}

#stage{position:relative;min-width:0;--bed:var(--field);--muted:color-mix(in srgb,var(--fg) 30%,var(--bg))}
#preview{position:absolute;inset:0}
#preview svg{display:block;width:100%;max-height:100%}
#grip{position:absolute;inset:0 auto 0 -20px;width:20px;display:grid;place-items:center;cursor:col-resize;touch-action:none}
#grip::before{content:"";width:4px;height:44px;border-radius:2px;background:var(--line)}
#grip:is(:hover,:active,:focus-visible)::before{background:var(--quiet)}
#app #grip:focus-visible{outline:none}
#flag{position:absolute;left:14px;top:14px;max-width:calc(100% - 28px);overflow-wrap:anywhere;background:#c62f34;color:#fff;border-radius:99px;padding:3px 11px;font-size:12px;font-weight:600}
</style></head><body><div id="app">
<div id="side"><div id="setup">
<div id="rows"></div>
<div id="tools" hidden><button class="link" id="ones">[[One of each|每套各 1 件]]</button><button class="link" id="estimate" title="[[Raise reserves to the outer brim width plus its gap. Larger entries are kept.|按外侧 Brim 宽度加间隙填入，保留更大的手填值]]">[[Room for brims|按 Brim 预留]]</button><button class="link" id="clear">[[Clear room|清零预留]]</button></div>
<div class="note" id="ask" role="alert" hidden><p id="askNames"></p><div><button class="link" id="askClear">[[Clear|清零]]</button><button class="link" id="askKeep">[[Keep both|仍然叠加]]</button></div></div>
<div class="note" id="review" hidden>[[Pose changed. Check the marked reserves.|零件姿态变了，请核对橙框里的预留]]</div>
<div class="note" id="warn" hidden></div>
<div id="fields">
<label for="spacing">[[Spacing|间距]]</label><span class="unit"><input type="number" id="spacing" value="2" min="0" max="50" step="any"><i>mm</i></span>
<label for="margin" title="[[Distance to the edge of the bed|到热床边缘的距离]]">[[Margin|边距]]</label><span class="unit"><input type="number" id="margin" value="3" min="0" max="50" step="any"><i>mm</i></span>
<label for="rotation_step">[[Rotate|旋转]]</label><select id="rotation_step">
<option value="0">[[Free|任意角度]]</option><option value="45">[[45° steps|每 45°]]</option><option value="90">[[90° steps|每 90°]]</option><option value="180">0° / 180°</option><option value="360">[[Off|不转]]</option></select>
<label for="max_count" title="[[With room to spare, the parts are pulled together in the middle of the bed|盘上还有空位时，零件会收拢到床中间]]">[[Limit|上限]]</label><span class="unit"><input type="number" id="max_count" min="1" max="1000" step="1" placeholder="[[None|不限]]"><i id="unit"></i></span>
<div id="rotationHint" hidden></div>
</div>
<details id="more"><summary id="summary">[[Advanced|高级]]</summary><div>
<label for="time_limit">[[Longest search|最长用时]]</label><span class="unit"><input type="number" id="time_limit" value="120" min="1" max="3600" step="any"><i>[[s|秒]]</i></span>
<label for="keep" title="[[Nothing on the plate moves. More of the ticked parts are added around it. Per set and Limit only count those.|盘上的零件都不动，只在空位里添加勾选的零件。「每套」和「上限」只算新增的]]">[[Keep the current layout, only fill the gaps|保留当前排列，只补空位]]</label><input type="checkbox" id="keep">
<label for="avoid_supports" class="support" title="[[Slices a copy in the background to get the real outline of the support|在后台切一次工程副本，取得支撑的真实轮廓]]">[[Keep clear of supports|避让支撑]]</label><input type="checkbox" id="avoid_supports" class="support" checked>
<label for="hold" class="support" title="[[Otherwise they turn in steps of 90° only|不勾选时也只按 90° 的倍数转]]">[[Do not rotate parts with support|带支撑的零件不旋转]]</label><input type="checkbox" id="hold" class="support">
<label for="avoid_prime_tower" class="tower">[[Keep clear of prime tower|避让擦拭塔]]</label><input type="checkbox" id="avoid_prime_tower" class="tower">
<label for="extras" title="[[Extra room around single parts, on top of the spacing. Brims get no room by default, and Orca merges those that meet.|给个别零件多留一圈，叠加在间距之外。默认不为 Brim 留位置，相遇时由 Orca 合并。]]">[[Extra room per part|按零件单独预留]]</label><input type="checkbox" id="extras">
</div></details>
<details id="logs"><summary>[[Log|日志]]</summary><pre id="log"></pre></details>
</div>
<div id="line"><i></i></div>
<div id="feedback">
<div id="headline"><div id="quantity"><span id="count">&nbsp;</span><span id="was"></span></div><span id="roundTime" hidden></span></div>
<div id="status" role="status">[[Reading the plate…|正在读取当前盘…]]</div>
<div id="advice" role="status" hidden></div>
<div id="details"><div id="comparison" hidden></div><div id="resultWarning" hidden></div><div id="poseWarning" hidden></div></div>
</div>
<div id="actions">
<button id="apply" hidden title="[[Changes the open project without saving it. Undo from the notification.|写入当前工程，不自动保存，可在通知里撤销]]">[[Apply|应用]]</button>
<button id="applySlice" hidden title="[[Also slices the plate, so that Orca checks the toolpaths|写入后立即切片，由 Orca 检查路径冲突]]">[[Apply and slice|应用并切片]]</button>
<button class="primary" id="start" disabled>[[Optimize|开始优化]]</button>
<button id="stop" hidden title="[[Keeps the best layout so far|保留目前最好的布局]]">[[Stop|停止]]</button>
</div></div>
<div id="stage"><div id="preview"></div><div id="flag" role="status" hidden></div>
<div id="grip" role="separator" aria-orientation="vertical" tabindex="0" title="[[Drag to change the width, double-click for automatic|拖动调整宽度，双击恢复自动]]"></div></div>
</div>
<script>
const $ = id => document.getElementById(id);
const send = m => window.orca && window.orca.postMessage(m);
const fields=['max_count','spacing','margin','time_limit','rotation_step'], switches=['avoid_supports','hold'];
const grey='#88939d', palette=['#39b7a1','#f3ad60','#91a7fa','#e87f9a','#a6c95e','#c798e9'];
let rows=[],original=null,active=[],turned=[],busy=false,haveResult=false,stopping=false,tower=false;
let earlier=[],kept=0;
let timer,marginAt=null,liveMargin='',pending,inspectTimer,sizeTimer,copyTimer,revision=0,maxClearance,note='',noteTitle='',slice=true;
let run=0,attempted=false,continuable=false,baseline=null,pendingLogs=[],bestCount=0,lastImproved=0,activeBase=0,reduced=false,foundBetter=false;
const debugTimings={draws:0,drawSeconds:0};
let column=0,side=300,bed=0,ratio=1,natural=0,longest=0;
function showStatus(text,err=false,title=text,advice=''){
  $('status').textContent=text;$('status').title=title;$('status').className=err?'err':'';
  $('advice').textContent=advice;$('advice').hidden=!advice;
}
function fitCount(){const el=$('count'),room=$('quantity').clientWidth;el.style.fontSize='18px';if(room>0 && el.scrollWidth>room)el.style.fontSize=Math.max(13,18*room/el.scrollWidth)+'px';}
function headline(text,was='',fewer=false){
  $('count').textContent=text;$('was').textContent=was;$('was').className=fewer?'fewer':'';fitCount();
}
const ago=s=>s<10?'[[just now|刚刚]]':(s<60?10*Math.floor(s/10)+'[[ s| 秒]]':Math.floor(s/60)+'[[ min| 分钟]]')+'[[ ago|前]]';
function addLog(line){
  const log=$('log'), follow=log.scrollHeight-log.scrollTop-log.clientHeight<20;
  log.append(document.createTextNode(line+'\n'));
  if(follow) log.scrollTop=log.scrollHeight;
}
// Whether a section is open is remembered. Opening it from there also ends up here, and must not move the page.
const opened={more:false,logs:false};
function toggled(id){
  const open=!!$(id).open, byUser=opened[id]!==open;
  if(id==='logs' && open) $('log').scrollTop=$('log').scrollHeight;
  if(!byUser) return;
  opened[id]=open;
  if(id==='logs' && open) $('logs').scrollIntoView({block:'end'});
  send({type:'sections',advanced:opened.more,log:opened.logs});
}
$('logs').ontoggle=()=>toggled('logs');
function countUp(text,limit){
  clearInterval(timer);
  const start=performance.now();
  $('line').className=limit?'':'wait';
  $('roundTime').hidden=!limit;
  const show=()=>{
    flushDisplay();
    const s=(performance.now()-start)/1000;
    if(limit){ $('line').firstChild.style.width=Math.min(100,100*s/limit)+'%';$('roundTime').textContent=Math.floor(s)+'/'+limit+'[[ s| 秒]]'; }
    if(stopping) return;
    if(liveMargin) showMargin(activeBase+s);
    else showStatus(text(Math.floor(s)));
  };
  show();
  timer=setInterval(show,1000);
}
function showMargin(now){
  const age=Math.max(0,Math.floor(now-marginAt));
  const detail=marginAt==null?'':' · [[Last gain |上次提升 ]]'+age+'[[ s ago| 秒前]]';
  showStatus(liveMargin+detail);
  const el=$('status');
  el.className='margin';
  if(el.scrollWidth>el.clientWidth) el.textContent=liveMargin;
}
function marginText(values,final=false){
  if(!values) return '';
  const [first,last]=values.map(v=>v.toFixed(2));
  const change=!final && values[1]>values[0] && first!==last;
  return '[[Min. margin |最小边距 ]]'+(change?first+' → ':'')+last+' mm';
}
function flushDisplay(){
  if(pending){
    const m=pending; pending=null;
    if(m.poses.length>bestCount){ bestCount=m.poses.length; lastImproved=m.last_improved??lastImproved;foundBetter=m.improved??true; }
    draw(m.poses);liveMargin=marginText(m.margin_change);marginAt=m.margin_at??null;
  }
  if(pendingLogs.length){ addLog(pendingLogs.join('\n')); pendingLogs=[]; }
}
function endPreview(){ liveMargin='';clearInterval(timer);clearTimeout(copyTimer);pending=null;flushDisplay();$('roundTime').hidden=true;$('line').className='';$('line').firstChild.style.width=''; }
const pad=16, gap=20;
function fit(){
  const app=$('app').getBoundingClientRect(), room=app.width-2*pad-gap;
  bed=(app.height-2*pad)*ratio;
  // Long names get the space beside the bed. Beyond that, the bed only gives way until they fit on two lines.
  const automatic=Math.max($('extras').checked?352:300,Math.min(natural,room-bed,560),Math.min(natural-longest/2+16,440));
  side=Math.round(Math.max(260,Math.min(column||automatic,room-240)));
  $('app').style.setProperty('--side',side+'px');
  $('app').style.setProperty('--stage',bed+'px');
  $('grip').ariaValueNow=side;
  fitCount();
}
function measure(){
  const scrollbar=$('rows').offsetWidth-$('rows').clientWidth;
  $('rows').classList.toggle('scrolls',scrollbar>0);
  $('rows').classList.add('flat');
  natural=$('rows').scrollWidth+scrollbar; longest=Math.max(0,...rows.map(r=>r.text.offsetWidth));
  $('rows').classList.remove('flat');
  fit();
}
function resizeColumn(width){ column=Math.max(1,width); fit(); column=side; }
const keepColumn=()=>send({type:'column',width:column});
$('grip').onpointerdown=e=>{ $('grip').setPointerCapture(e.pointerId); e.preventDefault(); };
$('grip').onpointermove=e=>{
  if(!$('grip').hasPointerCapture(e.pointerId)) return;
  const app=$('app').getBoundingClientRect(), edge=e.clientX-app.left-gap/2;
  // Column and bed stay in the middle of a wide window, so that both edges of the column move.
  resizeColumn(Math.min(edge-pad,2*edge-app.width+gap+bed));
};
$('grip').onpointerup=keepColumn;
$('grip').ondblclick=()=>{ column=0; fit(); keepColumn(); };
$('grip').onkeydown=e=>{ const step={ArrowLeft:-16,ArrowRight:16}[e.key]; if(step){ resizeColumn(side+step); keepColumn(); } };
window.onresize=()=>{ fit(); clearTimeout(sizeTimer); sizeTimer=setTimeout(()=>send({type:'size',width:innerWidth,height:innerHeight}),300); };
function make(tag,parent,cls,text){
  const el=document.createElement(tag);
  if(cls) el.className=cls;
  if(text!==undefined) el.textContent=text;
  parent.append(el);
  return el;
}
function head(){
  const line=make('div',$('rows'),'part head');
  make('span',line,'name','[[Part|零件]]');
  make('span',line,'set','[[Per set|每套]]').title='[[The layout keeps this ratio. The first instance on the plate is the template.|排版保持这个比例，以盘上第一个实例为模板]]';
  make('span',line,'reserve','[[Room (mm)|预留 mm]]');
  make('span',line,'total','[[Total|共]]');
}
function row(o,i){
  const colour=palette[i]||('hsl('+i*137.51+' 63% 60%)');
  const line=make('div',$('rows'),'part');
  const label=make('label',line,'name'), short=o.name.replace(/\.(stl|step|stp|obj|3mf|amf)$/i,'')||o.name; label.title=o.name;
  const check=make('input',label); check.type='checkbox'; check.checked=o.eligible; check.style.setProperty('--part',colour);
  line.classList.toggle('stuck',!o.eligible);
  const text=make('span',label,'',short);
  if(o.support) make('small',label,'tag','[[support|支撑]]');
  if(!o.eligible) label.title+='\n[[Cannot be arranged. Check that it is printable and that all copies share scale and mirroring.|无法排版，请检查是否可打印，以及各副本的缩放和镜像是否一致]]';
  const step=make('div',make('div',line,'set'),'step');
  const minus=make('button',step,'','−'), qty=make('input',step), plus=make('button',step,'','+');
  Object.assign(qty,{type:'number',min:1,max:1000,step:1,value:o.quantity,required:true});
  qty.ariaLabel=o.name+' · [[Per set|每套用量]]'; minus.ariaLabel='[[Fewer |减少]]'+o.name; plus.ariaLabel='[[More |增加]]'+o.name;
  minus.onclick=()=>{qty.stepDown();resetResult()};
  plus.onclick=()=>{qty.stepUp();resetResult()};
  check.onchange=qty.oninput=resetResult;
  const extra=make('input',make('div',line,'reserve'));
  Object.assign(extra,{type:'number',min:0,max:maxClearance,step:'any',value:o.printable?o.clearance:0,required:true});
  extra.ariaLabel=o.name+' · [[Extra room on every side (mm)|单侧预留 (mm)]]';
  extra.classList.toggle('review',o.changed_pose && o.printable);
  extra.oninput=()=>editExtras([{id:o.id,extra}]);
  return {...o,short,line,text,check,qty,minus,plus,extra,total:make('div',line,'total'),colour};
}
const selected=()=>rows.filter(r=>r.check.checked);
const each=()=>selected().reduce((n,r)=>n+Number(r.qty.value),0);
const extraValues=list=>Object.fromEntries(list.filter(r=>r.extra.validity.valid).map(r=>[r.id,Number(r.extra.value)]));
// Reserves entered while real supports are not kept clear may be meant for them.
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
  const params={keep:$('keep').checked,avoid_prime_tower:$('avoid_prime_tower').checked,avoid_supports:$('avoid_supports').checked,hold:$('hold').checked,
                clearances:extraValues(rows.filter(r=>r.printable))};
  for(const k of fields) params[k]=$(k).value;
  return {type,run,params,recipe:Object.fromEntries(selected().map(r=>[r.id,Number(r.qty.value)]))};
}
function refresh(){
  const chosen=selected(), ask=unsure();
  const valid=chosen.length && chosen.every(r=>r.qty.validity.valid) && rows.every(r=>r.extra.validity.valid) &&
              fields.every(k=>$(k).validity.valid && (k==='max_count' || $(k).value!==''));
  $('ask').hidden=busy || !ask.length;
  $('askNames').textContent=ask.map(r=>r.short).join('[[, |、]]')+'[[: the reserve may be meant for support, which is now kept clear by itself.|：原来的预留可能是给支撑的，现在会自动避让支撑]]';
  $('review').hidden=!rows.some(r=>r.extra.classList.contains('review'));
  $('app').classList.toggle('extras',$('extras').checked);
  $('app').classList.toggle('kits',rows.filter(r=>r.eligible).length>1);
  // Without a common divisor the ratio on the plate can be an odd one, such as 7 : 4 : 2.
  $('ones').hidden=busy || chosen.length<2 || !chosen.some(r=>Number(r.qty.value)>1);
  $('estimate').hidden=!$('extras').checked || !rows.some(r=>r.brim);
  $('clear').hidden=!$('extras').checked;
  $('tools').hidden=$('ones').hidden && $('clear').hidden;
  $('clear').disabled=busy || !rows.some(r=>r.printable && (Number(r.extra.value) || !r.extra.validity.valid));
  $('estimate').disabled=busy || !rows.some(r=>r.brim && r.extra.validity.valid && Number(r.extra.value)<r.brim);
  $('start').hidden=busy; $('start').disabled=!valid || !!ask.length;
  $('start').textContent=continuable?'[[Continue|继续优化]]':attempted?'[[Optimize again|重新优化]]':'[[Optimize|开始优化]]';
  $('start').classList.toggle('primary',!haveResult);
  $('stop').hidden=!busy; $('stop').disabled=stopping;
  $('apply').hidden=$('applySlice').hidden=busy || !haveResult;
  $('apply').disabled=$('applySlice').disabled=!valid;
  $('apply').classList.toggle('primary',!reduced && !slice); $('applySlice').classList.toggle('primary',!reduced && slice);
  const poses=$('keep').checked?[]:chosen.filter(r=>r.eligible && r.mixed_pose).map(r=>r.mixed_pose);
  $('poseWarning').hidden=!poses.length;
  $('poseWarning').textContent='[[All copies will lie like the first one, at the same height: |所有副本的朝向和高度会和首个副本一样：]]'+poses.map(p=>p.name).join('[[, |、]]');
  $('poseWarning').title=poses.map(p=>p.name+' · [[affected copies: |受影响副本：]]'+p.instances.join(', ')).join('\n');
  for(const k of [...fields,...switches,'extras','keep']) $(k).disabled=busy;
  $('avoid_prime_tower').disabled=busy || !tower;
  const changed=[];
  if($('keep').checked) changed.push('[[current layout stays|保留当前排列]]');
  if(Number($('time_limit').value)!==120) changed.push($('time_limit').value+'[[ s| 秒]]');
  if(rows.some(r=>r.support)){
    if(!$('avoid_supports').checked) changed.push('[[supports ignored|不避让支撑]]');
    if($('hold').checked) changed.push('[[supported parts keep their angle|带支撑的不转]]');
  }
  $('summary').textContent='[[Advanced|高级]]'+(changed.length && !$('more').open?' · '+changed.join(' · '):'');
  $('unit').textContent=!$('max_count').value?'':each()===1?'[[pcs|件]]':'[[sets|套]]';
  const support=chosen.some(r=>r.support), step=Number($('rotation_step').value);
  $('rotationHint').hidden=!support;
  $('rotationHint').textContent=$('hold').checked || step===360?'[[Parts with support keep their current angle.|带支撑的零件保持当前方向]]':
    step===180?'[[Parts with support turn by 0° or 180°.|带支撑的零件仅转 0° 或 180°]]':'[[Parts with support turn in 90° steps.|带支撑的零件仅按 90° 的倍数旋转]]';
  for(const r of rows){
    r.line.classList.toggle('off',!r.check.checked);
    r.line.children[1].title=r.check.checked?'':'[[Stays where it is|留在原位]]';
    r.check.disabled=busy || !r.eligible;
    r.extra.disabled=busy || !r.printable;
    r.qty.disabled=busy || !r.check.checked;
    r.minus.disabled=r.qty.disabled || Number(r.qty.value)<=1;
    r.plus.disabled=r.qty.disabled || Number(r.qty.value)>=1000;
  }
  measure();
}
$('more').ontoggle=()=>{ refresh();toggled('more'); };
const partsText=n=>n+(Math.abs(n)===1?'[[ part| 件]]':'[[ parts| 件]]');
const objectsText=n=>n+(Math.abs(n)===1?'[[ layout object| 个排版对象]]':'[[ layout objects| 个排版对象]]');
const setsText=n=>n+(Math.abs(n)===1?'[[ set| 套]]':'[[ sets| 套]]');
function flag(text='',title=''){ $('flag').textContent=text; $('flag').title=title; $('flag').hidden=!text; }
function totals(sets){
  for(const r of rows){
    const n=sets===undefined || !r.check.checked?r.instances:(kept?r.instances:0)+sets*r.qty.value;
    r.total.textContent=n; r.total.classList.toggle('new',n!==r.instances);
    r.total.title=n===r.instances?'':'[[Now |原来 ]]'+r.instances+'[[| 件]]';
  }
}
function inspectPlate(){
  clearTimeout(inspectTimer);
  revision++;
  original.querySelector('#conflicts').replaceChildren();
  flag();
  if(busy || !rows.every(r=>r.extra.validity.valid) || !['spacing','margin'].every(k=>$(k).value!=='' && $(k).validity.valid)) return;
  inspectTimer=setTimeout(()=>send({type:'inspect',revision,params:request('inspect').params}),120);
}
function resetResult(){
  if(haveResult || continuable) send({type:'discard',run});
  endPreview();run++;haveResult=stopping=continuable=reduced=foundBetter=false;note=noteTitle='';baseline=null;bestCount=0;
  $('comparison').hidden=true;$('count').title=$('was').title='';
  $('resultWarning').hidden=true;
  if(original){
    if(original.parentNode!==$('preview')) $('preview').replaceChildren(original);
    for(const g of original.querySelectorAll('[data-row]')){
      const r=rows[g.dataset.row],colour=r.check.checked?r.colour:grey;
      const width=r.extra.validity.valid?2*Number(r.extra.value):0;
      for(const [k,v] of Object.entries({fill:colour,stroke:colour,'stroke-width':width,'fill-opacity':width?1:.85,'stroke-opacity':'.26','stroke-linejoin':'round','paint-order':'stroke fill'})) g.setAttribute(k,v);
    }
    const t=original.querySelector('#tower');
    if(t) t.style.display=$('avoid_prime_tower').checked?'':'none';
    totals();
    const count=rows.reduce((n,r)=>n+r.instances,0);
    headline($('keep').checked || rows.some(r=>r.parts>1)?objectsText(count):partsText(count));
    showStatus(!selected().length?($('keep').checked?'[[Tick the parts to add|请勾选要添加的零件]]':'[[Tick at least one part|请至少勾选一个零件]]'):'[[Current plate|当前盘]]');
    inspectPlate();
  }
  refresh();
}
function draw(poses){
  const started=performance.now();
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
  const sets=poses.length/each(), added=poses.length;
  // Fewer in view or in total. Single objects that lose copies are named below instead.
  const counts=active.map((r,i)=>poses.filter(p=>p[3]===i).length), before=active.map((r,i)=>baseline?.counts?.[i]??r.instances);
  reduced=added>0 && !kept && (added<before.reduce((a,b)=>a+b,0) || each()>1 && sets<(baseline?.sets??0));
  const lost=added && !kept?active.map((r,i)=>counts[i]<before[i]?r.short+'[[: |：]]'+before[i]+' → '+counts[i]:'').filter(Boolean):[];
  const main=each()>1?setsText(sets):(baseline?.objects?objectsText(added):partsText(added));
  headline(added?(kept?'[[Added |新增 ]]':'')+main:'—');
  if(baseline){
    const units=baseline.objects?objectsText:partsText;
    const amount=(n,complete=Math.floor(n/each()))=>(each()>1?complete+(complete===1?'[[ complete set · | 完整套 · ]]':'[[ complete sets · | 完整套 · ]]'):'')+units(n);
    const retained=n=>baseline.kept_objects?objectsText(n):partsText(n);
    const delta=kept?added:added-baseline.count, sign=delta>=0?'+':'';
    const percent=baseline.valid && baseline.count>0?' ('+sign+(100*delta/baseline.count).toFixed(1)+'%'+
      (kept && baseline.kept_objects?'[[ by layout-object count|，按排版对象数]]':'')+')':'';
    const was=kept?'[[(|（保留 ]]'+kept+(baseline.kept_objects?(kept===1?'[[ object kept)| 个排版对象）]]':'[[ objects kept)| 个排版对象）]]'):'[[ kept)| 件）]]'):
      '[[(was |（原 ]]'+(each()>1?baseline.sets:baseline.count)+(each()>1?'[[| 套]]':baseline.objects?(baseline.count===1?'[[ object| 个排版对象]]':'[[ objects| 个排版对象]]'):'[[| 件]]')+'[[)|）]]';
    headline(added?(kept?'[[Added |新增 ]]':'')+main:busy?'—':kept?'[[No additions|未找到新增]]':'[[No usable layout|未找到可用布局]]',was,reduced);
    let text='[[Original baseline: |优化前基线：]]'+(kept?'[[kept |保留 ]]'+retained(kept):amount(baseline.count,baseline.sets));
    if(!baseline.valid) text+='[[ (does not meet current constraints)|（不符合当前约束）]]';
    if(added) text+='\n'+(kept?'[[Qualified additions: |合格新增：]]':'[[Qualified result: |合格结果：]]')+amount(added)+
      ' · [[Net change |净增加 ]]'+sign+units(delta)+percent;
    if(added && each()>1 && !kept) text+=' · '+(sets-baseline.sets>=0?'+':'')+setsText(sets-baseline.sets);
    if(!baseline.valid) text+='\n[[Counts only; the original plate is not a qualified comparison.|仅对照数量，原盘不作为合格提升基准]]';
    if(!baseline.fixed_valid) text+='\n'+(kept?'[[The retained layout does not meet current constraints. Only additions were checked.|保留盘面不符合当前约束；合格仅指新增部分]]':
      '[[The retained layout does not meet current constraints. Qualification covers the movable parts only.|保留盘面不符合当前约束；合格仅指本次排版部分]]');
    if(!kept && baseline.retained) text+='\n[[Also kept: |另保留：]]'+retained(baseline.retained);
    if(lost.length) text+='\n[[Fewer copies: |减件对象：]]'+lost.join('[[, |、]]');
    $('comparison').textContent=text;$('comparison').hidden=true;$('count').title=$('was').title=text;
    // One line each, in the same words during the search and after it. What asks nothing of the user is in the tooltip.
    const warnings=baseline.notice?[baseline.notice]:[];
    if(active.length>1 && lost.length) warnings.push(lost.slice(0,2).join('[[, |、]]')+(lost.length>2?'[[ and | 等，另有 ]]'+(lost.length-2)+'[[ more| 个]]':''));
    $('resultWarning').textContent=warnings.join('\n');$('resultWarning').hidden=!warnings.length;$('resultWarning').title=text;
  }
  totals(sets);
  debugTimings.draws++;debugTimings.drawSeconds+=(performance.now()-started)/1000;
  fitCount();
}
$('ones').onclick=()=>{for(const r of selected())r.qty.value=1;resetResult()};
$('clear').onclick=()=>{
  const list=rows.filter(r=>r.printable);
  for(const r of list) r.extra.value=0;
  editExtras(list);
};
$('estimate').onclick=()=>{
  const list=rows.filter(r=>r.brim && r.extra.validity.valid && Number(r.extra.value)<r.brim);
  for(const r of list) r.extra.value=r.brim;
  editExtras(list);
};
$('extras').onchange=()=>{
  // Hidden reserves would still count, so switching the column off clears them.
  if($('extras').checked) refresh(); else $('clear').onclick();
};
$('askClear').onclick=()=>{ const list=unsure(); for(const r of list) r.extra.value=0; editExtras(list); };
$('askKeep').onclick=()=>editExtras(unsure());
$('keep').onchange=()=>{
  // The ticks now say what to add. What is on the plate gives no ratio for that.
  const list=rows.filter(r=>r.eligible), on=$('keep').checked;
  if(on) earlier=list.map(r=>[r,r.check.checked,r.qty.value]);
  for(const [r,ticked,quantity] of earlier){
    r.check.checked=on?list.length===1:ticked;
    r.qty.value=on?1:quantity;
  }
  resetResult();
};
for(const k of [...fields,...switches,'avoid_prime_tower']) $(k).oninput=()=>{
  if(k!=='avoid_prime_tower') send({type:'preferences',params:{[k]:switches.includes(k)?$(k).checked:$(k).value}});
  if(k==='time_limit') refresh(); else resetResult();
};
$('start').onclick=()=>{
  if(!continuable) $('log').replaceChildren();
  endPreview();run++;attempted=true;busy=true;stopping=false;refresh();
  countUp(s=>'[[Preparing|正在准备]] · '+s+'[[ s| 秒]]');send(request('start'));
};
$('stop').onclick=()=>{ stopping=true;endPreview();refresh();send({type:'cancel',run});showStatus('[[Stopping…|正在停止…]]'); };
// The button under the pointer changes with the search. The second half of a double click must not press the new one.
$('actions').addEventListener('click',e=>{ if(e.detail>1) e.stopPropagation(); },true);
function apply(slice){ $('apply').disabled=$('applySlice').disabled=true;send({...request('apply'),slice}); }
window.addEventListener('keydown',e=>{
  if(e.key==='Enter' && reduced && haveResult && !busy && [$('apply'),$('applySlice')].includes(e.target)){
    e.preventDefault();e.stopImmediatePropagation();
  }
},true);
$('apply').onclick=()=>apply(false);
$('applySlice').onclick=()=>apply(true);
function setParams(p){
  for(const k of fields) if(k in p) $(k).value=p[k];
  $('avoid_supports').checked=p.avoid_supports!==false;
  $('hold').checked=p.hold===true;
  slice=p.slice??slice;
}
function onMsg(m){
  if(typeof m==='string') m=JSON.parse(m);
  if(m.run!==undefined && m.run!==run) return;
  switch(m.type){
  case 'init': setParams(m.params); column=m.column;
    opened.more=$('more').open=m.advanced===true;opened.logs=$('logs').open=m.log===true;break;
  case 'loaded': {
    maxClearance=m.max_clearance;
    $('rows').replaceChildren(); head();
    rows=m.objects.map(row); $('rows').style.setProperty('--rows',rows.length);
    const supported=rows.some(r=>r.support);
    for(const el of document.querySelectorAll('.support')) el.hidden=!supported;
    tower=m.bed.prime_tower; $('avoid_prime_tower').checked=tower && m.avoid_prime_tower;
    for(const el of document.querySelectorAll('.tower')) el.hidden=!tower;
    $('extras').checked=rows.some(r=>r.printable && r.clearance>0);
    $('warn').textContent=m.warnings.join('\n'); $('warn').hidden=!m.warnings.length;
    $('preview').innerHTML=m.svg; original=$('preview').firstElementChild;
    ratio=original.viewBox.baseVal.width/original.viewBox.baseVal.height;
    resetResult(); break;
  }
  case 'inspection':
    if(m.revision!==revision || busy || !original || original.parentNode!==$('preview')) return;
    if(m.error){addLog(m.error);return}
    original.querySelector('#conflicts').innerHTML=m.svg;
    if(m.count) flag(m.count+(m.more?'+':'')+(m.count===1 && !m.more?'[[ gap below target| 处距离不足]]':'[[ gaps below target| 处距离不足]]'),'[[Red marks: closer to each other or to the edge than set|红色标出小于目标间距或边距的位置]]'+(rows.some(r=>r.support)?'[[. Support is not included.|，未计支撑]]':''));
    return;
  case 'restore':
    setParams(m.params);
    $('avoid_prime_tower').checked=!!m.params.avoid_prime_tower;
    if(m.params.keep) $('keep').click();
    for(const r of rows){
      r.check.checked=r.id in m.recipe;
      if(r.check.checked) r.qty.value=m.recipe[r.id];
      if(r.id in m.params.clearances) r.extra.value=m.params.clearances[r.id];
    }
    $('extras').checked=rows.some(r=>r.printable && Number(r.extra.value)>0);
    resetResult();send(request('restored'));break;
  case 'status': busy=m.state==='busy';endPreview();
    if(!busy){stopping=false;continuable=m.continuable??continuable;}
    if(busy && m.phase) countUp(s=>m.text+' · '+s+'[[ s| 秒]]');
    else note && !busy && m.text!=='[[Stopped|已停止]]'?showStatus(note,false,noteTitle):showStatus(m.text);
    if(!busy && original?.isConnected) inspectPlate();
    break;
  case 'copy': {
    // Orca stands still while it exports. Paint the notice first.
    const text='[[Copying the project. Orca pauses for a few seconds…|正在复制工程，Orca 会停顿几秒…]]';
    countUp(s=>text+' · '+s+'[[ s| 秒]]');
    const expected=run;
    copyTimer=setTimeout(()=>{if(busy && !stopping && run===expected) send({type:'copy',run});},100);
    break;
  }
  case 'extract':
    countUp(s=>'[[Slicing in the background to get the supports|正在后台切片，提取支撑轮廓]] · '+s+'[[ s| 秒]]');
    addLog('[[Preparing supports…|正在准备支撑轮廓…]]');
    break;
  case 'preview': {
    clearTimeout(inspectTimer);
    active=m.ids.map(id=>rows.find(r=>r.id===id)); turned=m.turned; kept=m.kept;
    baseline=m.baseline??null;activeBase=m.elapsed??0;lastImproved=m.last_improved??0;bestCount=m.poses?.length??0;foundBetter=m.improved??foundBetter;
    $('preview').innerHTML=m.svg;draw(m.poses??[]);
    flag($('fixed-conflicts')?'[[Parts that stay put are too close|原位零件距离不足]]':'');
    countUp(s=>!bestCount?'[[Finding a layout…|寻找中…]]':!foundBetter?'[[Nothing better yet|暂未找到更好方案]]':
      '[[Last find |上次提升 ]]'+ago(Math.max(0,Math.floor(activeBase+s-lastImproved))),m.limit);
    break;
  }
  case 'log': if(busy) pendingLogs.push(m.line);else addLog(m.line);return;
  case 'progress':
    if(!busy || stopping) return;
    pending=m;
    return;
  case 'result':
    endPreview();attempted=continuable=true;haveResult=m.valid && m.count>0 && !m.blocked;baseline=m.baseline??baseline;draw(m.poses);
    if(!haveResult && !m.blocked)headline(kept?'[[No additions|未找到新增]]':'[[No usable layout|未找到可用布局]]',$('was').textContent);
    if(m.details)$('count').title=m.details;
    note=m.stopped?'[[Stopped|已停止]]':'[[Done|已完成]]';
    if(haveResult && m.margin_change)note+=' · '+marginText(m.margin_change,true);
    noteTitle=[m.min_gap==null?'':'[[smallest spacing |最小间距 ]]'+m.min_gap+' mm',m.min_edge==null?'':'[[smallest margin |最小边距 ]]'+m.min_edge+' mm'].filter(Boolean).join('[[, |，]]');
    noteTitle=haveResult && noteTitle?'[[Only the parts placed in this round: |仅指本轮排入的零件：]]'+noteTitle:note;
    if(haveResult && noteTitle!==note)$('count').title+=($('count').title?'\n':'')+noteTitle;
    $('was').title=$('count').title;
    if(m.reduction)reduced=m.reduction.any;
    if(m.cap){$('resultWarning').textContent+=($('resultWarning').textContent?'\n':'')+m.cap;$('resultWarning').hidden=false;}
    if(m.hints)$('count').title+=($('count').title?'\n':'')+m.hints;
    $('was').title=$('resultWarning').title=$('count').title;
    showStatus(note,false,noteTitle);
    break;
  case 'error': {
    endPreview();addLog(m.message);busy=stopping=false;
    if(m.retain===false){haveResult=continuable=reduced=false;}
    refresh();
    if(original?.isConnected) inspectPlate();
    // A short last line says what to do. It stays in view when the text above it has to scroll.
    const cut=m.message.lastIndexOf('\n'), split=cut>0 && m.message.length-cut<=200;
    showStatus(split?m.message.slice(0,cut):m.message,true,m.message,
      [split?m.message.slice(cut+1):'',haveResult?'[[The best layout so far is kept.|已保留目前最好的布局]]':''].filter(Boolean).join('\n'));
    return;
  }
  }
  refresh();
}
if(window.orca){ window.orca.onMessage(onMsg); send({type:'ready',width:innerWidth,height:innerHeight}); }
refresh();
</script></body></html>
"""


def page_html(chinese: bool = False) -> str:
    """Resolve static English/Chinese labels before inserting any project data."""
    return re.sub(r"\[\[([^|\]]*)\|([^\]]*)\]\]", lambda m: m[2 if chinese else 1], _TEMPLATE)
