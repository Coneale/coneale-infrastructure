import base64,json
from pai_mcp import server as m
from integrations.browser import controller as b

def test_browser_executable_from_path(monkeypatch):
    monkeypatch.setattr(b.shutil,"which",lambda name:"/usr/bin/chromium" if name=="chromium" else None)
    assert b.chrome_executable()=="/usr/bin/chromium"

def test_headed_qa_arguments(monkeypatch):
    monkeypatch.setattr(m,"_browser_task",lambda node,argv:(node,argv))
    assert m.browser_start("laptop",headed=True,qa=True)==("laptop",["start","--headed","--qa"])

def test_browser_screenshot_get_task(monkeypatch):
    jpeg=base64.b64encode(b"\xff\xd8\xfffixture").decode()
    task={"task_id":"test","status":"completed","operation":"exec","target_node":"linux-worker","payload":{"argv":m._helper_launcher("coneale-browser","hermes-browser")+["call","a"*24,"screenshot",'{"tab":"fixture"}']},"result":{"stdout":json.dumps({"ok":True,"mime":"image/jpeg","base64":jpeg,"scale":0.65})}}
    monkeypatch.setattr(m,"_api",lambda *args:task)
    out=m.get_task("test")
    assert out[1].type=="image" and out[1].data==jpeg
    assert jpeg not in out[0].text
    task["payload"]["argv"][2]="arbitrary script"
    result=m.get_task("test")
    assert isinstance(result,dict) and result["result"]==task["result"]

def test_desktop_plan_image(monkeypatch):
    jpeg=base64.b64encode(b"\xff\xd8fixture").decode()
    task={"task_id":"test","status":"completed","operation":"exec","payload":{"argv":m._helper_launcher("coneale-desktop","hermes-desktop")+["plan","{}"]},"result":{"stdout":json.dumps({"ok":True,"image":{"mime":"image/jpeg","base64":jpeg}})}}
    monkeypatch.setattr(m,"_api",lambda *args:task)
    assert m.get_task("test")[1].data==jpeg
