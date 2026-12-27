"""Bidirectional real page script / plugin messages with an offline host and DOM.

Node executes the shipped page script and its click handlers. Only DOM/native
Orca bindings are substitutes; no messages have their run field removed.
"""
import json
import re
import subprocess
import time

from test_page import HELP, NODE, PAGE
from test_page_continuation import CLOCK
from test_plugin import wait_closed

_Popen = subprocess.Popen  # support fixtures replace subprocess.Popen only for their slicer


class PageWindow:
    def __init__(self, pkg, reg, cap=None):
        self.reg, self.cap = reg, cap or pkg.OrcaNestScript()
        self.cap.execute()
        self.win = reg["windows"][-1]
        self.session = self.cap.active.session
        source = re.search(r"<script>(.*)</script>", self.win.kw["html"], re.DOTALL)[1]
        protocol = r"""
for(const id of ['apply','applySlice']){
  const classes=new Set;
  $(id).classList={toggle(k,on){if(on)classes.add(k);else classes.delete(k)},contains:k=>classes.has(k)};
}
const visibleLogs=[],originalLog=addLog;
addLog=line=>{visibleLogs.push(line);originalLog(line)};
const state=()=>({run,busy,haveResult,reduced,continuable,count:$('count').textContent,title:$('count').title,
  was:$('was').textContent,wasClass:$('was').className,round:$('roundTime').textContent,roundHidden:$('roundTime').hidden,
  status:$('status').textContent,advice:$('advice').textContent,statusTitle:$('status').title,warning:$('resultWarning').textContent,
  poseWarning:$('poseWarning').hidden?'':$('poseWarning').textContent,poseTitle:$('poseWarning').title,
  apply:{hidden:$('apply').hidden,disabled:$('apply').disabled,primary:$('apply').classList.contains('primary')},
  applySlice:{hidden:$('applySlice').hidden,disabled:$('applySlice').disabled,primary:$('applySlice').classList.contains('primary')},
  start:$('start').textContent,logs:visibleLogs.slice(),
  rows:rows.map(r=>({id:r.id,eligible:r.eligible,checked:r.check.checked,disabled:r.check.disabled})),
  keep:$('keep').checked,enterPrevented:globalThis.enterPrevented??null});
require('readline').createInterface({input:process.stdin}).on('line',line=>{
  try{
    const command=JSON.parse(line);
    if(command.message)onMsg(command.message);
    if(command.expression)eval(command.expression);
    process.stdout.write(JSON.stringify({messages:sent.splice(0),state:state()})+'\n');
  }catch(e){process.stdout.write(JSON.stringify({error:e.stack})+'\n')}
});
"""
        self.process = _Popen([NODE, "-e", PAGE + source + HELP + CLOCK + protocol],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding="utf-8")
        self.index, self.sent, self.state = 0, [], {}
        self.exchange()
        self.settle()

    def exchange(self, **command):
        self.process.stdin.write(json.dumps(command) + "\n")
        self.process.stdin.flush()
        reply = json.loads(self.process.stdout.readline())
        assert "error" not in reply, reply.get("error")
        self.state = reply["state"]
        for message in reply["messages"]:
            self.sent.append(message)
            self.win.kw["on_message"](message)
        return self.state

    def pump(self):
        while self.index < len(self.win.posted):
            message = self.win.posted[self.index]
            self.index += 1
            self.exchange(message=message)
        if self.session.waiting:
            self.exchange(expression="advance(100)")
        return self.state

    def action(self, expression):
        self.exchange(expression=expression)
        return self.pump()

    def settle(self, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump()
            if not self.session.busy and self.session.waiting is None and self.index == len(self.win.posted):
                return self.state
            self.session.join(.01)
            time.sleep(.001)
        raise AssertionError(f"page did not settle: {self.state}")

    def close(self):
        if self.win.open:
            self.win.close()
        self.session.join(3)
        wait_closed(self.cap)
        self.process.stdin.close()
        self.process.wait(3)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
