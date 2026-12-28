#!/opt/personal-ai/.venv/bin/python
"""Bounded desktop access using the installed computer-use-linux MCP and grim.
No root, service sandbox changes, public listener, or arbitrary upstream tool call.
Screenshot metadata maps displayed pixels to the full Wayland capture.
"""
from __future__ import annotations
import asyncio, base64, io, json, os, subprocess, sys, fcntl, shutil
from pathlib import Path

ACTIONS = {
    "windows": ("list_windows", set()),
    "apps": ("list_apps", set()),
    "focus": ("activate_window", {"app_id","pid","window_title","wm_class"}),
    "state": ("get_app_state", {"app_id","pid","app_name_or_bundle_identifier"}),
    "click": ("click", {"x","y","app_id","pid","window_title","button","click_count","name","role"}),
    "type": ("type_text", {"text","app_id","pid","window_title","name","role","element_identifier"}),
    "key": ("press_key", {"key","app_id","pid","window_title"}),
    "scroll": ("scroll", {"direction","pages","x","y","app_id","pid","window_title"}),
    "drag": ("drag", {"start_x","start_y","end_x","end_y","app_id","pid","window_title"}),
    "screenshot": (None,{"region_x","region_y","region_width","region_height"}),
    "doctor": ("doctor",set()),
}
ENV_KEYS = ("DISPLAY","WAYLAND_DISPLAY","XDG_RUNTIME_DIR","DBUS_SESSION_BUS_ADDRESS","XDG_CURRENT_DESKTOP")

def validated(action, args):
    if action not in ACTIONS or not isinstance(args,dict):raise ValueError("Unsupported desktop action")
    name,allowed=ACTIONS[action]
    if set(args)-allowed:raise ValueError("Unsupported desktop arguments")
    for k,v in args.items():
        if k in ("x","y","start_x","start_y","end_x","end_y","region_x","region_y","region_width","region_height"):
            if type(v) is not int or not 0<=v<=16384:raise ValueError("Coordinates must be capture pixels")
        elif k in ("pid","pages","click_count"):
            if type(v) is not int or not 1<=v<=1000000:raise ValueError("Invalid numeric argument")
        elif not isinstance(v,str) or not v or len(v)>(4000 if k=="text" else 512) or "\x00" in v:
            raise ValueError("Invalid text argument")
    if action in ("focus","type","key") and "window_title" in args:
        args={**args,"title":args["window_title"]}
        del args["window_title"]
    if action=="state":
        args={**args,"include_screenshot":False,"interactive_only":True,"max_nodes":150}
    if action in ("click","type","key","scroll","drag","focus"):
        args={**args,"screenshot_after":False}
    return name,args

def environment():
    runtime=Path(f"/run/user/{os.getuid()}")
    # The execution node must not require the native Hermes framework or its profile.
    if not runtime.is_dir() or runtime.stat().st_uid != os.getuid():
        raise RuntimeError("No owner graphical runtime directory")
    sockets=sorted(p for p in runtime.glob("wayland-*") if p.is_socket())
    if len(sockets)!=1:
        raise RuntimeError("Expected exactly one owner Wayland display; inspect session")
    session={}
    probe=subprocess.run(["systemctl","--user","show-environment"],capture_output=True,text=True,timeout=5)
    if probe.returncode==0:
        for line in probe.stdout.splitlines():
            key,sep,value=line.partition("=")
            if sep and key in ENV_KEYS:session[key]=value
    # Never invent a compositor, display number, or transfer unrelated environment variables.
    return {**{k:v for k,v in os.environ.items() if k in ("HOME","PATH","LANG","USER","LOGNAME")},
            **session,"WAYLAND_DISPLAY":sockets[0].name,"XDG_RUNTIME_DIR":str(runtime),
            "DBUS_SESSION_BUS_ADDRESS":f"unix:path={runtime}/bus"}

def screenshot(env,region=None):
    r=subprocess.run(["grim","-t","png","-"],env=env,capture_output=True,timeout=12,check=True)
    # Pillow is installed in Raspberry Pi OS's system Python, not our API venv.
    helper="""import sys,io,json,base64
from PIL import Image
im=Image.open(io.BytesIO(sys.stdin.buffer.read())).convert('RGB')
w,h=im.size
region=json.loads(sys.argv[1])
x,y,rw,rh=region if region else (0,0,w,h)
if not (0<=x<w and 0<=y<h and 0<rw<=w-x and 0<rh<=h-y):
 raise SystemExit('Screenshot region outside capture')
im=im.crop((x,y,x+rw,y+rh))
for bound in (1000,800,640,480,360):
 out=im.copy();out.thumbnail((bound,bound))
 for quality in (65,45,30):
  buf=io.BytesIO();out.save(buf,format='JPEG',quality=quality,optimize=True)
  if buf.tell()<=17000:
   print(json.dumps({'mime':'image/jpeg','base64':base64.b64encode(buf.getvalue()).decode(),'capture_width':w,'capture_height':h,'image_width':out.width,'image_height':out.height,'region_x':x,'region_y':y,'region_width':rw,'region_height':rh}));sys.exit(0)
raise SystemExit('Could not fit screenshot within task result limit')
"""
    p=subprocess.run(["/usr/bin/python3","-c",helper,json.dumps(region)],input=r.stdout,capture_output=True,timeout=15,check=True)
    return json.loads(p.stdout)

def backend_executable(name):
    candidate=Path.home()/".local/bin"/name
    if candidate.is_file() and os.access(candidate,os.X_OK):return str(candidate)
    found=shutil.which(name)
    if found:return found
    raise RuntimeError("Required desktop backend is not installed: "+name)

async def native_call(env, tool, args):
    """Use the pinned, native wlroots protocol backend; never replay portal input.

    wayland-mcp 0.5+ resolves the host and sandbox targets through its
    target-selection registry. When --tools filters out target_select, the
    registry is empty even though doctor can see the compositor; calls then
    fail with "unknown target 'host'". Register and explicitly select the
    owner desktop for each one-shot CLI process.
    """
    exe=backend_executable("wayland-mcp")
    allowed="target_select,desktop_info,click,type_text,key,scroll,drag"
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    async with stdio_client(StdioServerParameters(command=str(exe),args=["--tools",allowed],env=env)) as (reader,writer):
        async with ClientSession(reader,writer) as session:
            await session.initialize()
            selected=await session.call_tool("target_select",{"target":"host"})
            if selected.isError:
                raise RuntimeError("Could not select the owner Wayland desktop")
            selected_text="\n".join(x.text for x in selected.content if x.type=="text")
            try: selection=json.loads(selected_text)
            except Exception as exc: raise RuntimeError("Wayland target selection returned an invalid response") from exc
            if selection.get("active_target")!="host":
                raise RuntimeError("Wayland backend did not select the owner desktop")
            result=await session.call_tool(tool,args)
            if result.isError:
                raise RuntimeError("Native Wayland action was rejected; inspect the desktop before retrying")
            content="\n".join(x.text for x in result.content if x.type=="text")
            try:return json.loads(content)
            except Exception as exc: raise RuntimeError("Wayland action returned an invalid response") from exc

async def native_input(action, args, env):
    if action == "type":
        wtype = shutil.which("wtype")
        if wtype:
            # One-shot paste backends can exit before the application consumes the
            # clipboard. Virtual-keyboard text avoids modifying the owner's clipboard.
            sent = subprocess.run([wtype, "--", args["text"]], env=env,
                                  capture_output=True, text=True, timeout=15)
            if sent.returncode != 0:
                raise RuntimeError("Wayland text was not dispatched by wtype")
            return {"dispatched": True, "ok": True, "backend": "wtype"}
        result = await native_call(env, "type_text", {"text": args["text"], "mode": "paste"})
        if result.get("paste_consumed") is not True:
            raise RuntimeError("Clipboard delivery was not confirmed; no automatic replay")
        return result
    layout=await native_call(env,"desktop_info",{})
    outputs=layout.get("outputs",[])
    if len(outputs)!=1 or outputs[0].get("transform")!="Normal" or outputs[0].get("scale")!=1.0 or outputs[0].get("logical",{}).get("x")!=0 or outputs[0].get("logical",{}).get("y")!=0:
        raise RuntimeError("Native input requires a single unrotated 1x output; inspect layout")
    bounds=outputs[0]["logical"]
    def point(x,y):
        if not 0<=x<bounds["width"] or not 0<=y<bounds["height"]:
            raise ValueError("Point outside desktop")
        return {"x":x,"y":y,"space":"logical"}
    if action=="click":
        a=point(args["x"],args["y"])
        if "button" in args:a["button"]=args["button"]
        if "click_count" in args:
            if not 1<=args["click_count"]<=3:raise ValueError("Click count 1–3")
            a["count"]=args["click_count"]
        return await native_call(env,"click",a)
    if action=="key":
        aliases={"CTRL":"ctrl","CONTROL":"ctrl","ALT":"alt","SHIFT":"shift","SUPER":"logo","META":"logo","ENTER":"Return","ESC":"Escape","ESCAPE":"Escape","TAB":"Tab","SPACE":"space","BACKSPACE":"BackSpace","DELETE":"Delete","HOME":"Home","END":"End","PAGEUP":"Page_Up","PAGEDOWN":"Page_Down"}
        keys=[aliases.get(k.strip().upper(),k.strip().lower()) for k in args["key"].split("+")]
        modifiers=[k for k in keys if k in ("ctrl","alt","shift","logo")]
        ordinary=[k for k in keys if k not in ("ctrl","alt","shift","logo")]
        if len(ordinary)!=1:raise ValueError("A key chord must contain exactly one non-modifier key")
        wtype=shutil.which("wtype")
        if wtype:
            argv=[wtype]
            for modifier in modifiers:argv.extend(["-M",modifier])
            argv.extend(["-k",ordinary[0]])
            for modifier in reversed(modifiers):argv.extend(["-m",modifier])
            sent=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=4)
            if sent.returncode!=0:raise RuntimeError("Wayland key chord was not dispatched by wtype")
            return {"dispatched":True,"ok":True,"backend":"wtype","keys":keys}
        return await native_call(env,"key",{"keys":keys})
    if action=="drag":return await native_call(env,"drag",{"from":point(args["start_x"],args["start_y"]),"to":point(args["end_x"],args["end_y"])})
    direction=args["direction"]
    pages=args.get("pages",1)
    if direction not in ("up","down","left","right") or not 1<=pages<=10:raise ValueError("Invalid scroll direction or pages")
    delta={"up":(0,-1),"down":(0,1),"left":(-1,0),"right":(1,0)}[direction]
    a={"dx":delta[0]*pages*3,"dy":delta[1]*pages*3}
    if "x" in args and "y" in args:a.update(point(args["x"],args["y"]))
    return await native_call(env,"scroll",a)

def _focus_was_confirmed(value):
    """Accept only the computer-use-linux exact-window focus confirmation."""
    return (
        isinstance(value, dict)
        and value.get("ok") is True
        and isinstance(value.get("focus"), dict)
        and value["focus"].get("exact_window_focused") is True
    )

def focus_with_wlrctl(env,title):
    """Use labwc's foreign-toplevel protocol when the generic focus backend cannot."""
    exe=shutil.which("wlrctl")
    if not exe or not env.get("WAYLAND_DISPLAY"):
        return None
    listed=subprocess.run([exe,"toplevel","list"],env=env,capture_output=True,text=True,timeout=4)
    if listed.returncode!=0:
        return None
    matches=[]
    for line in listed.stdout.splitlines():
        app_id,sep,window_title=line.strip().partition(": ")
        if sep and window_title==title:
            matches.append(app_id)
    if len(matches)>1:
        raise RuntimeError("The requested window title is ambiguous; refusing desktop input")
    if not matches:
        raise RuntimeError("Exact requested window was not found; refusing desktop input")
    focused=subprocess.run([exe,"toplevel","focus","title:"+title],env=env,capture_output=True,text=True,timeout=4)
    if focused.returncode!=0:
        raise RuntimeError("labwc could not focus the exact requested window")
    verified=subprocess.run([exe,"toplevel","find","title:"+title,"state:active"],env=env,capture_output=True,text=True,timeout=4)
    if verified.returncode!=0:
        raise RuntimeError("labwc did not confirm exact-window focus")
    return {"ok":True,"focus":{"exact_window_focused":True,"window_title":title,"app_id":matches[0],"backend":"wlrctl"}}


async def focus_native_target(env, title):
    """Focus and verify the requested window before sending native seat input.

    Starting computer-use-linux and asking it to enumerate windows can change
    the active surface on Labwc. Therefore, do not enumerate before input.
    Ask its supported activation method to focus this exact title, verify the
    compositor's fresh focus report, close that MCP process, then use the
    wlroots virtual input protocol in a separate session.
    """
    wlr_focus=focus_with_wlrctl(env,title)
    if wlr_focus is not None:
        return wlr_focus
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    async with stdio_client(StdioServerParameters(
        command=backend_executable("computer-use-linux"), args=["mcp"], env=env
    )) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            tools = {tool.name: tool.inputSchema for tool in (await session.list_tools()).tools}
            schema = tools.get("activate_window", {})
            properties = schema.get("properties", {})
            if "title" not in properties:
                raise RuntimeError("Installed desktop backend cannot target a window by title")
            args = {"title": title}
            if "screenshot_after" in properties:
                args["screenshot_after"] = False
            result = await session.call_tool("activate_window", args)
            if result.isError:
                raise RuntimeError("Desktop backend could not focus the requested window")
            content = "\n".join(item.text for item in result.content if item.type == "text")
            try:
                focused = json.loads(content)
            except Exception as exc:
                raise RuntimeError("Desktop backend returned an invalid focus result") from exc
            if not _focus_was_confirmed(focused):
                raise RuntimeError("Desktop backend did not confirm exact-window focus")
            return focused

async def invoke(action,args):
    name,args=validated(action,args)
    env=environment()
    if action in {"windows", "apps"} and shutil.which("wlrctl"):
        listed = subprocess.run([shutil.which("wlrctl"), "toplevel", "list"], env=env,
                                capture_output=True, text=True, timeout=4)
        if listed.returncode != 0:
            raise RuntimeError("Compositor window enumeration failed")
        windows = []
        for line in listed.stdout.splitlines()[:100]:
            app, sep, title = line.partition(": ")
            if sep:
                windows.append({"app_id": app[:512], "window_title": title[:512]})
        return {"ok": True, "action": action, "backend": "wlrctl", "windows": windows,
                "truncated": len(listed.stdout.splitlines()) > 100}
    if action=="screenshot":
        keys=("region_x","region_y","region_width","region_height")
        if args and set(args)!=set(keys):raise ValueError("Specify all four region coordinates")
        region=[args[k] for k in keys] if args else None
        return {"ok":True,"action":action,"image":screenshot(env,region)}
    if action=="focus" and "title" in args:
        focused=await focus_native_target(env,args["title"])
        return {"ok":True,"action":action,"text":json.dumps(focused),"truncated":False}
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    if action in ("click", "type", "key", "scroll", "drag") and ((Path.home()/".local/bin/wayland-mcp").is_file() or shutil.which("wayland-mcp")):
        # Enumeration by computer-use-linux can restore its previously active
        # surface. Focus the exact requested target first, then send the native
        # Wayland input in a fresh process. Do not replay input after any error.
        title=args.get("window_title") or args.get("title")
        if not title:
            raise ValueError("Native input requires exact window_title from windows")
        await focus_native_target(env, title)
        native_args={k:v for k,v in args.items() if k not in ("window_title","title","screenshot_after")}
        if set(native_args)&{"app_id","pid","name","role","element_identifier"}:
            raise ValueError("Use exact window_title and pixel coordinates for native input")
        result=await native_input(action,native_args,env)
        if result.get("dispatched") is not True:
            raise RuntimeError("Native Wayland backend did not confirm input dispatch")
        return {"ok":result.get("ok",True) is not False,"action":action,"backend":"wayland-mcp","result":result}
    async with stdio_client(StdioServerParameters(command=backend_executable("computer-use-linux"),args=["mcp"],env=env)) as (r,w):
        async with ClientSession(r,w) as s:
            await s.initialize()
            schemas={t.name:t.inputSchema for t in (await s.list_tools()).tools}
            if name not in schemas or set(args)-set(schemas[name].get("properties",{})):
                raise RuntimeError("Installed desktop backend does not support these arguments")
            result=await s.call_tool(name,args)
            content=[x.text for x in result.content if x.type=="text"]
            # Preserve structured text where possible; no truncation masquerading as complete JSON.
            text="\n".join(content)
            return {"ok":not result.isError,"action":action,"text":text[:18000],"truncated":len(text)>18000}

async def plan(args):
    """A bounded batch against one exact window, focused once before input."""
    if not isinstance(args,dict) or set(args)-{"window_title","steps","screenshot"}:
        raise ValueError("Invalid plan")
    title=args.get("window_title");steps=args.get("steps")
    if not isinstance(title,str) or not title or len(title)>512 or not isinstance(steps,list) or not 1<=len(steps)<=6:
        raise ValueError("Exact window title and 1–6 steps required")
    if type(args.get("screenshot",True)) is not bool:raise ValueError("Invalid screenshot flag")
    prepared=[]
    for step in steps:
        if not isinstance(step,dict) or set(step)!={"action","arguments"} or step["action"] not in {"focus","click","type","key","scroll","drag"} or not isinstance(step["arguments"],dict):
            raise ValueError("Unsupported plan step")
        action=step["action"];a=step["arguments"]
        if set(a)&{"window_title","title","app_id","pid","name","role","element_identifier","wm_class"}:raise ValueError("Plan uses one exact window")
        a={**a,"window_title":title}
        _,checked=validated(action,a)
        required={"focus":set(),"click":{"x","y"},"type":{"text"},"key":{"key"},"scroll":{"direction"},"drag":{"start_x","start_y","end_x","end_y"}}[action]
        if not required.issubset(checked):raise ValueError("Missing step argument")
        prepared.append((action,checked))
    env=environment()
    results=[]
    try:
        await focus_native_target(env,title)
    except Exception as e:
        return {"ok":False,"action":"plan","completed":results,"failed_step":0,"error":str(e)[:400],"note":"Exact-window focus failed; no plan input was sent"}
    for i,(action,checked) in enumerate(prepared):
        try:
            if action!="focus":
                # Seat ownership can change between steps; re-check exact focus each time.
                await focus_native_target(env,title)
                native_args={k:v for k,v in checked.items() if k not in ("window_title","title","screenshot_after")}
                result=await native_input(action,native_args,env)
                if not isinstance(result,dict) or result.get("dispatched") is not True:
                    raise RuntimeError("Native input dispatch not verified")
                await asyncio.sleep(0.15)
            results.append({"step":i+1,"action":action,"ok":True})
        except Exception as e:
            return {"ok":False,"action":"plan","completed":results,"failed_step":i+1,"error":str(e)[:400],"note":"Inspect actual desktop before retrying; prior actions may have executed"}
    out={"ok":True,"action":"plan","completed":results,"note":"Input dispatched; inspect final state to verify application outcome"}
    if args.get("screenshot",True):
        try:out["image"]=screenshot(environment())
        except Exception as e:out["observation_error"]=str(e)[:300];out["ok"]=False
    return out

async def dispatch(action,args):
    return await plan(args) if action=="plan" else await invoke(action,args)

def main():
    try:
        if len(sys.argv)!=3 or len(sys.argv[2])>12000:raise ValueError("Usage: hermes-desktop ACTION JSON")
        lockdir=Path.home()/".local/share/hermes-desktop"
        lockdir.mkdir(mode=0o700,parents=True,exist_ok=True)
        fd=os.open(lockdir/"seat.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"w") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            result=asyncio.run(asyncio.wait_for(dispatch(sys.argv[1],json.loads(sys.argv[2])),timeout=100 if sys.argv[1]=="plan" else 35))
        print(json.dumps(result,ensure_ascii=False))
        if not result["ok"]:raise SystemExit(1)
    except Exception as e:
        while isinstance(e,BaseExceptionGroup) and e.exceptions:
            e=e.exceptions[0]
        print(json.dumps({"ok":False,"error":str(e)[:500]}))
        raise SystemExit(1)
if __name__=="__main__":main()
