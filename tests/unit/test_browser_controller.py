from integrations.browser import controller as c
from pai_mcp import server
import pytest

@pytest.mark.parametrize("url",["file:///etc/passwd","javascript:alert(1)","https://user:pass@example.com","data:text/html,a"])
def test_url_restrictions(url):
    with pytest.raises(ValueError):
        c.check_url(url)

def test_fetch_cleanup_on_failure(monkeypatch):
    calls=[]
    monkeypatch.setattr(c,"start",lambda headed=False:{"session":"s"})
    def request(session,op,args):
        calls.append(op)
        if op=="navigate":
            raise RuntimeError("navigation failed")
        return {"ok":True}
    monkeypatch.setattr(c,"request",request)
    with pytest.raises(RuntimeError):
        c.fetch("https://example.com")
    assert calls==["navigate","close"]

def test_fetch_cleanup_success(monkeypatch):
    calls=[]
    monkeypatch.setattr(c,"start",lambda headed=False:{"session":"s"})
    def request(session,op,args):
        calls.append(op)
        return {"ok":True,"tab":"t"}
    monkeypatch.setattr(c,"request",request)
    assert c.fetch("https://example.com")["ok"]
    assert calls==["navigate","snapshot","close"]

def test_browser_mcp_forwards_through_existing_policy(monkeypatch):
    monkeypatch.setattr(server,"submit_task",lambda node,op,payload:(node,op,payload))
    node,op,payload=server.browser_action("pi5","a"*24,"close",{})
    assert node=="pi5" and op=="exec"
    assert payload["argv"][-3:]==["a"*24,"close","{}"]
    with pytest.raises(ValueError):
        server.browser_action("pi5","bad","close",{})

def test_last_tab_closes_session(monkeypatch):
    class CDP:
        def call(self,*args,**kwargs):
            raise AssertionError("last tab should close by session shutdown")
    b=c.Browser(CDP())
    monkeypatch.setattr(b,"tab",lambda tab:"s")
    monkeypatch.setattr(b,"tabs",lambda:[{"tab":"t"}])
    assert b.action("close",{"tab":"t"})["session_closed"]

def test_qa_rejects_public_navigation():
    b=c.Browser(None,qa=True)
    with pytest.raises(ValueError,match="loopback"):
        b.action("navigate",{"url":"https://example.com"})
    with pytest.raises(ValueError,match="loopback"):
        c.fetch("https://example.com",qa=True)

def test_ipc_uses_private_writable_home(monkeypatch,tmp_path):
    monkeypatch.setattr(c.Path,"home",lambda:tmp_path)
    monkeypatch.setenv("XDG_RUNTIME_DIR","/unavailable-owner-runtime")
    path=c.runtime()
    assert path==tmp_path/".local/share/hermes-browser/ipc"
    assert path.stat().st_mode & 0o077 == 0
    assert c.sockpath("a"*24).parent==path


def test_browser_locks_are_scoped_to_the_actual_profile(tmp_path):
    normal=tmp_path/"persistent"/"profile"
    qa=tmp_path/"qa-session"/"profile"
    assert c.profile_lock_path(normal)==normal.with_name("profile.lock")
    assert c.profile_lock_path(qa)==qa.with_name("profile.lock")
    assert c.profile_lock_path(normal)!=c.profile_lock_path(qa)
