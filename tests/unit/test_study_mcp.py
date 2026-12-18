import json
import pytest
from pai_mcp import server as m

def test_study_tools_scope_and_worker(monkeypatch):
    monkeypatch.setattr(m, "_api", lambda *args: {"nodes": [{"node_id": "pi5", "status": "online"}]})
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":["terminal:execute","files:read","files:write"]})
    monkeypatch.setattr(m,"submit_task",lambda node,op,payload:{"node":node,"op":op,"payload":payload})
    result=m.study_prepare_sources("CN",["Heading"],[{"file":"book.pdf","role":"textbook"}])
    assert result["node"]=="pi5" and result["op"]=="exec"
    argv=result["payload"]["argv"]
    assert argv[:3]==["python3","-c",m._STUDY_LAUNCHER] and argv[3]=="prepare"
    assert json.loads(argv[4])["topics"]==["Heading"]
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":["terminal:execute","files:read"]})
    with pytest.raises(PermissionError):m.study_package_notes("a"*32)
    assert m.study_list_resources()["node"]=="pi5"
    assert m.study_resume()["payload"]["argv"][3]=="jobs"
    assert m.study_resume("a"*32)["payload"]["argv"][3]=="workflow"
    with pytest.raises(PermissionError):m.study_advance("a"*32)
    with pytest.raises(PermissionError):m.study_review_section("a"*32,1,[],{},[])

    with pytest.raises(ValueError):m._study_task("arbitrary",{})

def test_study_preview_result_checks_task_and_image(monkeypatch):
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":["terminal:execute","files:read"]})
    payload={"argv":["python3","-c",m._STUDY_LAUNCHER,"preview","{}"]}
    fixture={"target_node":"pi5","operation":"exec","payload":payload,"status":"completed","result":{"stdout":json.dumps({"mime":"image/jpeg","base64":"/9g=","width":1})}}
    monkeypatch.setattr(m,"_api",lambda *args:fixture)
    assert m.study_result("example")[1].mimeType=="image/jpeg"
    fixture["target_node"]="oracle"
    with pytest.raises(ValueError):m.study_result("example")
    fixture["target_node"]="workstation-2"
    assert m.study_result("example")[1].mimeType=="image/jpeg"


def test_study_task_falls_back_to_online_non_pi5_worker(monkeypatch):
    monkeypatch.setattr(m, "client_capabilities", lambda: {"scopes": ["terminal:execute", "files:read"]})
    monkeypatch.setattr(
        m,
        "_api",
        lambda method, path: {
            "nodes": [
                {"node_id": "pi5", "status": "offline", "capabilities": ["study"]},
                {"node_id": "fedora", "status": "online", "capabilities": ["study"], "metadata": {"memory_available_kb": 4096}},
            ]
        },
    )
    captured = {}
    monkeypatch.setattr(m, "submit_task", lambda node, op, payload: captured.update({"node": node, "op": op, "payload": payload}) or captured)
    res = m.study_list_resources()
    assert res["node"] == "fedora"



def test_study_rejects_unqualified_worker_when_pi_is_offline(monkeypatch):
    monkeypatch.setattr(m, "_api", lambda *args: {
        "nodes": [
            {"node_id": "pi5", "status": "offline", "capabilities": ["study"]},
            {"node_id": "instabox", "status": "online", "capabilities": ["terminal"]},
        ],
    })
    with pytest.raises(RuntimeError, match="NO_ELIGIBLE_WORKER"):
        m._select_study_node()
