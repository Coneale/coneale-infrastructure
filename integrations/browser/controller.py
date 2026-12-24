#!/usr/bin/env python3
"""On-demand, owner-local Chrome controller. CDP travels only over inherited pipes.

No open debugging port, arbitrary JS, personal browser profile, or root privileges.
Run with Python 3.10+ and a normal sandboxed Chrome installation.
"""
from __future__ import annotations
import argparse
import json
import os
import re
import select
import shutil
import socket
import socketserver
import subprocess
import sys
import time
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

IDLE_SECONDS = 300
MAX_SECONDS = 1800
MAX_TABS = 4
MAX_REQUEST = 24_000
MAX_RESPONSE = 28_000
SESSION_RE = re.compile(r"^[a-f0-9]{24}$")
def chrome_executable():
    for name in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser"):
        candidate=shutil.which(name)
        if candidate:return candidate
    raise RuntimeError("Install a supported sandboxed Chrome or Chromium package")


def runtime() -> Path:
    # The enrolled worker mounts the session runtime directory read-only.
    # Keep only application-owned sockets, logs and disposable QA profiles
    # in our existing writable home; the Wayland and D-Bus sockets are unchanged.
    path = Path.home() / ".local/share/hermes-browser/ipc"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise RuntimeError("Browser runtime directory is not private")
    return path


def sockpath(session):
    if not SESSION_RE.fullmatch(session):
        raise ValueError("Invalid session identifier")
    return runtime() / f"{session}.sock"


def check_url(url):
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 32 for c in url):
        raise ValueError("Invalid URL")
    p = urlsplit(url)
    if p.scheme not in ("https", "http") or not p.hostname or p.username or p.password:
        raise ValueError("Only HTTP(S) URLs without embedded credentials are supported")
    return url


def positive_ref(ref):
    if type(ref) is not int or not 1 <= ref <= 80:
        raise ValueError("Use an element reference from the current snapshot")
    return ref


class PipeCDP:
    def __init__(self, profile: Path, log, headed=False, qa=False):
        flags = ["--remote-debugging-pipe", f"--user-data-dir={profile}",
                 "--no-first-run", "--no-default-browser-check",
                 "--disable-background-mode", "--window-size=1000,760"]
        if qa:
            # Disposable localhost QA only: no owner credentials or existing keyring.
            flags += ["--password-store=basic"]
        if not headed:
            flags += ["--headless"]
        elif os.environ.get("WAYLAND_DISPLAY"):
            flags += ["--ozone-platform=wayland"]
        # Map the pipe descriptors exactly as required by Chromium. No user
        # input is interpolated into the shell fragment.
        self.p = subprocess.Popen(
            ["/bin/sh", "-c", 'exec 3<&0 4>&1 1>&2; exec "$@"', "chrome", chrome_executable(), *flags, "about:blank"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
            start_new_session=True)
        self.buffer = b""
        self.seq = 0

    def call(self, method, params=None, session=None, timeout=12):
        self.seq += 1
        msg = {"id": self.seq, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.p.stdin.write(json.dumps(msg).encode() + b"\x00")
        self.p.stdin.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while b"\x00" in self.buffer:
                raw, self.buffer = self.buffer.split(b"\x00", 1)
                data = json.loads(raw)
                if data.get("id") != self.seq:
                    continue
                if "error" in data:
                    raise RuntimeError(f"CDP {method}: {data['error'].get('message', 'failed')}")
                return data.get("result", {})
            if not select.select([self.p.stdout], [], [], max(0, deadline-time.monotonic()))[0]:
                break
            chunk = os.read(self.p.stdout.fileno(), 65536)
            if not chunk:
                raise RuntimeError("Chrome process disconnected")
            self.buffer += chunk
            if len(self.buffer) > 8_000_000:
                raise RuntimeError("CDP response exceeds limit")
        raise TimeoutError(f"Chrome timed out: {method}")

    def close(self):
        try:
            self.call("Browser.close", timeout=3)
        except Exception:
            pass
        if self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait(timeout=3)
        self.p.stdin.close()
        self.p.stdout.close()


SNAPSHOT = """(() => {
const visible = e => {const r=e.getBoundingClientRect(), s=getComputedStyle(e);
return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none';};
globalThis.__hermesElements = Array.from(document.querySelectorAll(
'a[href],button,input,textarea,select,[role=button],[role=link],[contenteditable=true]'))
.filter(e=>visible(e) && !e.disabled && e.type!=='hidden').slice(0,80);
return {title:document.title.slice(0,300), url:location.href.slice(0,2048),
text:(document.body?.innerText||'').slice(0,6500),
elements:globalThis.__hermesElements.map((e,i)=>({ref:i+1,tag:e.tagName.toLowerCase(),
type:e.getAttribute('type')||'',role:e.getAttribute('role')||'',
name:(e.getAttribute('aria-label')||e.getAttribute('placeholder')||e.innerText||e.getAttribute('title')||'').trim().slice(0,180)}))};
})()"""


class Browser:
    def __init__(self, cdp, qa=False):
        self.cdp = cdp
        self.qa = qa
        self.attached = {}
        self.worlds = {}
        self.snapshots = {}

    def tabs(self):
        result = [x for x in self.cdp.call("Target.getTargets").get("targetInfos", [])
                  if x.get("type") == "page"]
        # Pop-ups belong to this isolated agent browser too. Limit resource
        # use even when pages open new targets.
        for extra in result[MAX_TABS:]:
            self.cdp.call("Target.closeTarget", {"targetId":extra["targetId"]})
        return [{"tab":x["targetId"], "url":x.get("url","")[:2048],
                 "title":x.get("title","")[:300]} for x in result[:MAX_TABS]]

    def tab(self, tab):
        ids = {t["tab"] for t in self.tabs()}
        if tab not in ids:
            raise ValueError("Unknown tab; list this session's tabs")
        if tab not in self.attached:
            self.attached[tab] = self.cdp.call("Target.attachToTarget",
                {"targetId":tab,"flatten":True})["sessionId"]
        return self.attached[tab]

    def eval(self, tab, expression, fresh=False):
        s = self.tab(tab)
        if fresh or tab not in self.worlds:
            frame = self.cdp.call("Page.getFrameTree",session=s)["frameTree"]["frame"]["id"]
            self.worlds[tab] = self.cdp.call("Page.createIsolatedWorld",
                {"frameId":frame,"worldName":"hermes-agent"},s)["executionContextId"]
        out = self.cdp.call("Runtime.evaluate", {"expression":expression,
            "contextId":self.worlds[tab],"returnByValue":True,"awaitPromise":True},s)
        if out.get("exceptionDetails"):
            raise RuntimeError("Page action failed or snapshot expired; take a new snapshot")
        return out["result"].get("value")

    def element(self, tab, ref, snapshot):
        positive_ref(ref)
        if not isinstance(snapshot, str) or self.snapshots.get(tab) != snapshot:
            raise ValueError("Snapshot expired; request a new snapshot")
        return f"globalThis.__hermesElements[{ref-1}]"

    def action(self, op, a):
        if op == "tabs":
            return {"tabs":self.tabs()}
        if op == "navigate":
            url=check_url(a.get("url"))
            if self.qa and urlsplit(url).hostname not in {"127.0.0.1","::1"}:
                raise ValueError("Disposable QA mode accepts literal loopback fixture URLs only")
            tab=a.get("tab")
            if tab is None:
                tabs=self.tabs()
                if len(tabs) == 1 and tabs[0]["url"] == "about:blank":
                    tab=tabs[0]["tab"]
                else:
                    if len(tabs)>=MAX_TABS: raise ValueError("Tab limit reached; close an unused tab")
                    tab=self.cdp.call("Target.createTarget",{"url":"about:blank"})["targetId"]
            s=self.tab(tab)
            self.worlds.pop(tab,None); self.snapshots.pop(tab,None)
            result=self.cdp.call("Page.navigate",{"url":url},s,timeout=20)
            if result.get("errorText"): raise RuntimeError("Navigation failed: "+result["errorText"])
            # A navigation may still be loading. Snapshot can be called again.
            time.sleep(.7)
            return {"tab":tab,"tabs":self.tabs()}
        if op == "close":
            tab=a.get("tab")
            if tab is None:
                return {"closed":True,"session_closed":True}
            self.tab(tab)
            if len(self.tabs()) == 1:
                return {"closed":True,"tabs":[],"session_closed":True}
            self.cdp.call("Target.closeTarget",{"targetId":tab})
            self.attached.pop(tab,None);self.worlds.pop(tab,None);self.snapshots.pop(tab,None)
            tabs=self.tabs()
            return {"closed":True,"tabs":tabs,"session_closed":not tabs}
        tab=a.get("tab")
        s=self.tab(tab)
        if op == "snapshot":
            import secrets
            data=self.eval(tab,SNAPSHOT,fresh=True)
            snap=secrets.token_hex(8);self.snapshots[tab]=snap
            return {"tab":tab,"snapshot":snap,**data}
        if op == "click":
            el=self.element(tab,a.get("ref"),a.get("snapshot"))
            pos=self.eval(tab,f"""(()=>{{const e={el};if(!e?.isConnected)throw Error('stale');
e.scrollIntoView({{block:'center',inline:'center'}});const r=e.getBoundingClientRect();
return {{x:r.x+r.width/2,y:r.y+r.height/2}};}})()""")
            self.cdp.call("Input.dispatchMouseEvent",{"type":"mousePressed","button":"left","clickCount":1,**pos},s)
            self.cdp.call("Input.dispatchMouseEvent",{"type":"mouseReleased","button":"left","clickCount":1,**pos},s)
            self.snapshots.pop(tab,None)
            return {"clicked":True}
        if op == "type":
            text=a.get("text")
            if not isinstance(text,str) or len(text)>4000:raise ValueError("Text limit is 4000 characters")
            el=self.element(tab,a.get("ref"),a.get("snapshot"))
            # No typing into passwords or one-time-code fields.
            focused=self.eval(tab,f"""(()=>{{const e={el};if(!e?.isConnected || e.disabled || e.readOnly ||
e.type==='password' || e.autocomplete==='one-time-code' ||
!(e.matches('input,textarea,[contenteditable=true]')))return false;
e.focus();return document.activeElement===e;}})()""")
            if not focused:raise ValueError("Element is not an eligible editable field")
            if a.get("clear"):
                self.cdp.call("Input.dispatchKeyEvent",{"type":"rawKeyDown","key":"a","code":"KeyA","modifiers":2,"windowsVirtualKeyCode":65},s)
                self.cdp.call("Input.dispatchKeyEvent",{"type":"keyUp","key":"a","code":"KeyA","modifiers":2,"windowsVirtualKeyCode":65},s)
            self.cdp.call("Input.insertText",{"text":text},s)
            self.snapshots.pop(tab,None)
            return {"typed":True}
        if op == "screenshot":
            for scale in (.65,.4,.25):
                dims=self.cdp.call("Page.getLayoutMetrics",session=s)["cssVisualViewport"]
                result=self.cdp.call("Page.captureScreenshot",{"format":"jpeg","quality":35,
                    "clip":{"x":dims["pageX"],"y":dims["pageY"],"width":dims["clientWidth"],
                            "height":dims["clientHeight"],"scale":scale}},s)
                if len(result["data"])<23000:
                    return {"mime":"image/jpeg","base64":result["data"],"scale":scale}
            raise RuntimeError("Screenshot exceeds remote result limit")
        raise ValueError("Unsupported browser action")


def serve(session, headed, qa=False):
    if qa:
        with tempfile.TemporaryDirectory(prefix="qa-",dir=runtime()) as temporary:
            return _serve(session,headed,Path(temporary)/"profile",qa=True)
    return _serve(session,headed,Path.home()/".local/share/hermes-browser/profile")

def profile_lock_path(profile: Path) -> Path:
    """Return an exclusive lock beside the profile it protects."""
    profile=Path(profile)
    return profile.with_name(profile.name + ".lock")


def _serve(session, headed, profile, qa=False):
    path=sockpath(session)
    profile.mkdir(parents=True,exist_ok=True,mode=0o700)
    if profile.is_symlink() or profile.stat().st_uid != os.getuid() or profile.stat().st_mode & 0o077:
        raise RuntimeError("Browser profile is not private")
    import fcntl
    with profile_lock_path(profile).open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        os.umask(0o077)
        with (runtime()/f"{session}.log").open("wb") as log:
            cdp=PipeCDP(profile,log,headed,qa=qa)
            try:
                cdp.call("Browser.getVersion",timeout=15)
                browser=Browser(cdp,qa=qa)
                # Verify a live renderer, not merely a working browser process.
                tab=browser.tabs()[0]["tab"]
                assert browser.eval(tab,"1+1",fresh=True)==2
                class Handler(socketserver.StreamRequestHandler):
                    def handle(self):
                        self.connection.settimeout(5)
                        try:
                            line=self.rfile.readline(MAX_REQUEST+1)
                            if len(line)>MAX_REQUEST:raise ValueError("Request too large")
                            data=json.loads(line)
                            reply=browser.action(data["op"],data.get("args",{}))
                            if reply.get("session_closed"):self.server.closing=True
                            answer={"ok":True,**reply}
                        except Exception as e:
                            answer={"ok":False,"error":str(e)[:400]}
                        raw=json.dumps(answer,ensure_ascii=False).encode()
                        if len(raw)>MAX_RESPONSE:raw=b'{"ok":false,"error":"Result exceeds output limit"}'
                        self.wfile.write(raw+b"\n")
                with socketserver.UnixStreamServer(str(path),Handler) as server:
                    path.chmod(0o600)
                    server.timeout=1
                    server.closing=False
                    started=last=time.monotonic()
                    while not server.closing and time.monotonic()-started<MAX_SECONDS and time.monotonic()-last<IDLE_SECONDS:
                        if select.select([server.socket],[],[],1)[0]:
                            server.handle_request()
                            last=time.monotonic()
            finally:
                cdp.close()
                path.unlink(missing_ok=True)


def request(session, op, args):
    data=json.dumps({"op":op,"args":args},ensure_ascii=False).encode()+b"\n"
    if len(data)>MAX_REQUEST:raise ValueError("Request exceeds size limit")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.settimeout(40)
        client.connect(str(sockpath(session)))
        client.sendall(data)
        with client.makefile("rb") as f:
            return json.loads(f.readline(MAX_RESPONSE+1))


def start(headed=False, qa=False):
    import secrets
    memory = Path("/proc/meminfo").read_text()
    available = re.search(r"^MemAvailable:\s+(\d+) kB", memory, re.MULTILINE)
    if available and int(available.group(1)) < 1024 * 1024:
        raise RuntimeError("Less than 1 GiB available; use a different worker")
    session=secrets.token_hex(12)
    # This is an ordinary owner-level application unit, not a privileged
    # service restart. No existing service or sandbox settings are changed.
    args=["systemd-run","--user","--collect","--unit=hermes-browser-"+session,
          "--property=RuntimeMaxSec=1900","--property=MemoryHigh=700M",
          "--property=MemoryMax=1100M","--property=KillMode=control-group",
          sys.executable,str(Path(__file__).resolve()),"serve",session]
    if headed: args.append("--headed")
    if qa: args.append("--qa")
    r=subprocess.run(args,capture_output=True,text=True,timeout=10)
    if r.returncode:raise RuntimeError("Could not launch owner browser unit")
    deadline=time.monotonic()+25
    while time.monotonic()<deadline:
        try:
            result=request(session,"tabs",{})
            if result.get("ok"):return {"session":session,**result,"idle_seconds":IDLE_SECONDS}
        except (OSError,ValueError): pass
        time.sleep(.3)
    subprocess.run(["systemctl","--user","stop","hermes-browser-"+session+".service"],capture_output=True,timeout=10)
    raise RuntimeError("Chrome session did not become ready; inspect owner unit journal")


def fetch(url, headed=False, qa=False):
    """One-shot read; close the entire owned session even when navigation fails."""
    check_url(url)
    if qa and urlsplit(url).hostname not in {"127.0.0.1","::1"}:raise ValueError("QA requires a loopback fixture URL")
    session = (start(headed,qa=True) if qa else start(headed))["session"]
    try:
        result = request(session, "navigate", {"url":url})
        if not result.get("ok"):
            return result
        return request(session,"snapshot",{"tab":result["tab"]})
    finally:
        try:
            request(session,"close",{})
        except OSError:
            pass


def main():
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest="cmd",required=True)
    sub.add_parser("doctor")
    p=sub.add_parser("start");p.add_argument("--headed",action="store_true");p.add_argument("--qa",action="store_true")
    p=sub.add_parser("fetch");p.add_argument("url");p.add_argument("--headed",action="store_true");p.add_argument("--qa",action="store_true")
    p=sub.add_parser("serve");p.add_argument("session");p.add_argument("--headed",action="store_true");p.add_argument("--qa",action="store_true")
    p=sub.add_parser("call");p.add_argument("session");p.add_argument("op",choices=["tabs","navigate","snapshot","click","type","screenshot","close"]);p.add_argument("args",nargs="?",default="{}")
    a=parser.parse_args()
    if a.cmd=="serve":
        serve(a.session,a.headed,a.qa);return
    try:
        if a.cmd=="doctor":
            out={"ok":True,"browser":chrome_executable(),"ipc":str(runtime()),"architecture":os.uname().machine,"user_systemd":subprocess.run(["systemctl","--user","show-environment"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5).returncode==0,"note":"Prerequisites only; run a fixture for live acceptance"}
        else:
            out=start(a.headed,a.qa) if a.cmd=="start" else fetch(a.url,a.headed,a.qa) if a.cmd=="fetch" else request(a.session,a.op,json.loads(a.args))
        print(json.dumps(out,ensure_ascii=False))
        if not out.get("ok"):raise SystemExit(1)
    except Exception as e:
        print(json.dumps({"ok":False,"error":str(e)[:400]}))
        raise SystemExit(1)


if __name__=="__main__":main()
