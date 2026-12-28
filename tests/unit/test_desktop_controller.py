import json,base64
import pytest
from integrations.desktop import controller as c
from pai_mcp import server as m

def test_exact_window_selector_translation():
    name,args=c.validated("focus",{"window_title":"fixture"})
    assert name=="activate_window" and args["title"]=="fixture"
    assert args["screenshot_after"] is False
    with pytest.raises(ValueError):
        c.validated("click",{"screenshot_file_path":"/etc/shadow"})

def test_native_click_maps_single_output_and_rejects_outside(monkeypatch):
    import asyncio
    calls=[]
    async def call(env,tool,args):
        calls.append((tool,args))
        if tool=="desktop_info":
            return {"outputs":[{"transform":"Normal","scale":1.0,"logical":{"x":0,"y":0,"width":1440,"height":900}}]}
        return {"dispatched":True}
    monkeypatch.setattr(c,"native_call",call)
    assert asyncio.run(c.native_input("click",{"x":320,"y":131},{}))["dispatched"]
    assert calls[-1]==("click",{"x":320,"y":131,"space":"logical"})
    with pytest.raises(ValueError):asyncio.run(c.native_input("click",{"x":1440,"y":0},{}))
    assert calls[-1][0]=="desktop_info"

def test_native_key_uses_wtype_for_wayland_chords(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    calls=[]
    async def call(env,tool,args):
        calls.append((tool,args))
        return {"outputs":[{"transform":"Normal","scale":1.0,"logical":{"x":0,"y":0,"width":1440,"height":900}}]}
    monkeypatch.setattr(c,"native_call",call)
    monkeypatch.setattr(c.shutil,"which",lambda name:"/usr/bin/wtype" if name=="wtype" else None)
    monkeypatch.setattr(c.subprocess,"run",lambda argv,**kwargs:(calls.append(("wtype",argv)) or SimpleNamespace(returncode=0,stdout="",stderr="")))
    result=asyncio.run(c.native_input("key",{"key":"CTRL+L"},{}))
    assert result["dispatched"] and result["backend"]=="wtype"
    assert calls[-1]==("wtype",["/usr/bin/wtype","-M","ctrl","-k","l","-m","ctrl"])


def test_native_type_uses_clipboard_paste(monkeypatch):
    monkeypatch.setattr(c.shutil,"which",lambda _:None)
    import asyncio
    calls=[]
    async def call(env,tool,args):
        calls.append((tool,args))
        if tool=="desktop_info":
            return {"outputs":[{"transform":"Normal","scale":1.0,"logical":{"x":0,"y":0,"width":1440,"height":900}}]}
        return {"dispatched":True,"paste_consumed":True}
    monkeypatch.setattr(c,"native_call",call)
    result=asyncio.run(c.native_input("type",{"text":"https://example.com"},{}))
    assert result["paste_consumed"] is True
    assert calls[-1]==("type_text",{"text":"https://example.com","mode":"paste"})


def test_labwc_focus_uses_unique_exact_title(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    calls=[]
    def run(argv,**kwargs):
        calls.append(argv)
        if argv[1:3]==["toplevel","list"]:
            return SimpleNamespace(returncode=0,stdout="google-chrome: Example Domain - Google Chrome\n",stderr="")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(c.shutil,"which",lambda name:"/usr/bin/wlrctl" if name=="wlrctl" else None)
    monkeypatch.setattr(c.subprocess,"run",run)
    result=asyncio.run(c.focus_native_target({"WAYLAND_DISPLAY":"wayland-0"},"Example Domain - Google Chrome"))
    assert result["focus"]["exact_window_focused"] is True
    assert result["focus"]["backend"]=="wlrctl"
    assert calls[1]==["/usr/bin/wlrctl","toplevel","focus","title:Example Domain - Google Chrome"]
    assert calls[2]==["/usr/bin/wlrctl","toplevel","find","title:Example Domain - Google Chrome","state:active"]


def test_labwc_focus_rejects_ambiguous_titles(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    monkeypatch.setattr(c.shutil,"which",lambda name:"/usr/bin/wlrctl" if name=="wlrctl" else None)
    monkeypatch.setattr(c.subprocess,"run",lambda argv,**kwargs:SimpleNamespace(returncode=0,stdout="app-a: Duplicate\napp-b: Duplicate\n",stderr=""))
    with pytest.raises(RuntimeError,match="ambiguous"):
        asyncio.run(c.focus_native_target({"WAYLAND_DISPLAY":"wayland-0"},"Duplicate"))

def test_native_focus_confirmation_requires_exact_target():
    assert c._focus_was_confirmed({"ok":True,"focus":{"exact_window_focused":True}})
    assert not c._focus_was_confirmed({"ok":True,"focus":{"exact_window_focused":False}})
    assert not c._focus_was_confirmed({"ok":True})

def test_native_input_focuses_target_before_dispatch(monkeypatch,tmp_path):
    import asyncio
    (tmp_path/".local/bin").mkdir(parents=True)
    (tmp_path/".local/bin/wayland-mcp").touch()
    monkeypatch.setattr(c.Path,"home",lambda:tmp_path)
    monkeypatch.setattr(c,"environment",lambda:{"WAYLAND_DISPLAY":"wayland-0"})
    calls=[]
    async def focus(env,title):
        calls.append(("focus",title))
        return {"ok":True,"focus":{"exact_window_focused":True}}
    async def native(action,args,env):
        calls.append(("input",action,args))
        return {"dispatched":True}
    monkeypatch.setattr(c,"focus_native_target",focus)
    monkeypatch.setattr(c,"native_input",native)
    out=asyncio.run(c.invoke("type",{"text":"harmless probe","window_title":"Probe"}))
    assert out["ok"] is True
    assert calls==[("focus","Probe"),("input","type",{"text":"harmless probe"})]

def test_desktop_result_image_content(monkeypatch):
    jpeg=base64.b64encode(b"\xff\xd8test").decode()
    monkeypatch.setattr(m,"_api",lambda *args,**kwargs:{"status":"completed","operation":"exec","payload":{"argv":["python3","-c","import os,sys; p=os.path.expanduser('~/.local/bin/hermes-desktop'); os.execv(p,[p,*sys.argv[1:]])","screenshot","{}"]},"result":{"stdout":json.dumps({"ok":True,"image":{"mime":"image/jpeg","base64":jpeg,"image_width":480,"image_height":300,"capture_width":1440,"capture_height":900}})}})
    out=m.desktop_result("task")
    assert out[1].type=="image" and out[1].data==jpeg
    assert json.loads(out[0].text)["image_metadata"]["capture_width"]==1440

def test_coneale_desktop_result_accepts_branded_launcher(monkeypatch):
    jpeg=base64.b64encode(b"\xff\xd8\xfffixture").decode()
    monkeypatch.setattr(m,"_api",lambda *args,**kwargs:{"status":"completed","operation":"exec","payload":{"argv":[
        "python3","-c","import os,sys; base=os.path.expanduser('~/.local/bin/')",
        "coneale-desktop","hermes-desktop","screenshot","{}"
    ]},"result":{"stdout":json.dumps({"ok":True,"image":{"mime":"image/jpeg","base64":jpeg}})}})
    out=m.desktop_result("task")
    assert json.loads(out[0].text)["ok"] is True

def test_get_task_returns_screenshot_as_mcp_image_content(monkeypatch):
    jpeg=base64.b64encode(b"\xff\xd8\xfffixture").decode()
    task={"task_id":"task_fixture","status":"completed","operation":"exec","target_node":"pi5",
          "created_at":"2026-12-04T00:00:00Z","completed_at":"2026-12-04T00:00:01Z",
          "payload":{"argv":["/home/bchbenjamin/.local/bin/coneale-desktop","screenshot","{}"]},
          "result":{"returncode":0,"stdout":json.dumps({"ok":True,"action":"screenshot","image":{"mime":"image/jpeg","base64":jpeg,"capture_width":1440,"capture_height":900}})}}
    monkeypatch.setattr(m,"_api",lambda *args,**kwargs:task)
    result=m.get_task("task_fixture")
    assert [block.type for block in result]==["text","image"]
    assert result[1].mimeType=="image/jpeg" and result[1].data==jpeg
    assert jpeg not in result[0].text

def test_get_task_does_not_promote_arbitrary_command_output_to_image(monkeypatch):
    jpeg=base64.b64encode(b"\xff\xd8\xfffixture").decode()
    task={"task_id":"task_fixture","status":"completed","operation":"exec","target_node":"pi5",
          "payload":{"argv":["python3","-c","print('hello')"]},
          "result":{"returncode":0,"stdout":json.dumps({"image":{"mime":"image/jpeg","base64":jpeg}})}}
    monkeypatch.setattr(m,"_api",lambda *args,**kwargs:task)
    result=m.get_task("task_fixture")
    assert isinstance(result,dict) and result["result"]==task["result"]
    assert result["context_handoff"]["default_visibility"]=="owner_shared"

def test_discovery_scope_and_routes(monkeypatch):
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":["context:read","terminal:execute"]})
    r=m.discover_addons("desktop")
    row=next(x for x in r["addons"] if x["id"]=="computer-use-linux")
    assert row["tools"]==["desktop_action","desktop_plan","desktop_result"]
    assert not any(x["id"]=="beeper" for x in m.discover_addons()["addons"])

def test_plan_prevalidates_focuses_once_and_stops(monkeypatch):
    import asyncio
    calls=[]
    async def focus(env,title):
        calls.append(("focus",title))
        return {"ok":True,"focus":{"exact_window_focused":True}}
    async def native(action,args,env):
        calls.append((action,args))
        return {"dispatched":action!="type"}
    monkeypatch.setattr(c,"environment",lambda:{"WAYLAND_DISPLAY":"wayland-0"})
    monkeypatch.setattr(c,"focus_native_target",focus)
    monkeypatch.setattr(c,"native_input",native)
    steps=[{"action":"key","arguments":{"key":"CTRL+L"}},{"action":"type","arguments":{"text":"test"}},{"action":"key","arguments":{"key":"ENTER"}}]
    out=asyncio.run(c.plan({"window_title":"fixture","steps":steps,"screenshot":False}))
    assert out["failed_step"]==2
    assert calls[0]==("focus","fixture")
    assert [x[0] for x in calls if x[0]!="focus"]==["key","type"]
    calls.clear()
    steps[2]["arguments"]={"x":1}
    with pytest.raises(ValueError):asyncio.run(c.plan({"window_title":"fixture","steps":steps}))
    assert not calls


def test_crop_arguments_validated():
    assert c.validated("screenshot",{"region_x":100,"region_y":200,"region_width":640,"region_height":400})[1]["region_width"]==640
    with pytest.raises(ValueError):
        c.validated("screenshot",{"region_x":-1})


def test_native_type_wtype_avoids_owner_clipboard(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr(c.shutil, "which", lambda _: "/usr/bin/wtype")
    monkeypatch.setattr(c.subprocess, "run", lambda argv, **kw: (calls.append(argv) or SimpleNamespace(returncode=0)))
    result = asyncio.run(c.native_input("type", {"text": "Unicode ✓"}, {}))
    assert result["backend"] == "wtype"
    assert calls == [["/usr/bin/wtype", "--", "Unicode ✓"]]


def test_native_paste_must_confirm_consumption(monkeypatch):
    import asyncio
    monkeypatch.setattr(c.shutil, "which", lambda _: None)
    async def native(*_): return {"dispatched": True, "paste_consumed": False}
    monkeypatch.setattr(c, "native_call", native)
    with pytest.raises(RuntimeError, match="not confirmed"):
        asyncio.run(c.native_input("type", {"text": "fixture"}, {}))


def test_native_window_enumeration_uses_current_compositor(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    monkeypatch.setattr(c, "environment", lambda: {"WAYLAND_DISPLAY": "wayland-0"})
    monkeypatch.setattr(c.shutil, "which", lambda _: "/usr/bin/wlrctl")
    monkeypatch.setattr(c.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="chrome: Fixture\neditor: Work\n"))
    result = asyncio.run(c.invoke("windows", {}))
    assert result["windows"] == [{"app_id": "chrome", "window_title": "Fixture"}, {"app_id": "editor", "window_title": "Work"}]
