import json
from pathlib import Path
import pytest
from pai_mcp import server as m

ROOT = Path(__file__).resolve().parents[2]

def test_catalog_is_documented_and_unique():
    rows = json.loads((ROOT/"pai_mcp/capability_catalog.json").read_text())["capabilities"]
    assert len({r["id"] for r in rows}) == len(rows)
    assert all((ROOT/r["doc"]).is_file() for r in rows)

def test_catalog_scope_filter(monkeypatch):
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":["context:read"]})
    ids = {r["id"] for r in m.list_shared_capabilities()["capabilities"]}
    assert "unslop-anything" in ids and "beeper" not in ids

def test_skill_read_pagination_and_traversal(monkeypatch):
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":["context:read"]})
    a=m.read_shared_skill("unslop-anything",limit=100)
    assert len(a["text"])==100 and a["next_offset"]==100
    b=m.read_shared_skill("unslop-anything","reference/web.md")
    assert b["text"]
    with pytest.raises(ValueError):
        m.read_shared_skill("unslop-anything","../../server.py")

def test_skill_scope(monkeypatch):
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":[]})
    with pytest.raises(PermissionError):
        m.read_shared_skill("unslop-anything")

def test_all_registered_skills_have_pinned_files(monkeypatch):
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":["context:read"]})
    rows=json.loads((ROOT/"pai_mcp/capability_catalog.json").read_text())["capabilities"]
    skills=[r["id"] for r in rows if r["kind"]=="skill"]
    assert len(skills)==29
    for name in skills:
        data=m.read_shared_skill(name)
        assert data["text"].startswith("---")
        info=json.loads(m.read_shared_skill(name,"UPSTREAM.json")["text"])
        if info.get("kind")=="coneale-authored-adapter":
            import hashlib
            assert hashlib.sha256(data["text"].encode()).hexdigest()==info["sha256"]
            continue
        if name=="study-notes":
            assert info["original_prompt"].startswith("recovered verbatim")
            assert "Drive PROMPT.md" in info["original_learn"]
            assert m.read_shared_skill(name,"reference/workflow.md")["text"]
            continue
        if name=="video-production":
            assert info["catalog"]=="reference/repositories.json"
            assert "Pinned video-production references" in m.read_shared_skill(name,"reference/repositories.md")["text"]
            catalog=json.loads((ROOT/"pai_mcp/shared_skills/video-production/reference/repositories.json").read_text())
            assert len(catalog)==13 and len({r["id"] for r in catalog})==13
            assert all(len(r["commit"])==40 for r in catalog)
            continue
        assert len(info["commit"])==40
        assert m.read_shared_skill(name,"LICENSE")["text"]
        if name!="unslop-anything":
            assert m.read_shared_skill(name,"reference/upstream.md",limit=500)["text"]
            assert "hooks:" not in data["text"].split("---")[1]
    with pytest.raises(ValueError):
        m.read_shared_skill("awesome-claude-skills")


def test_native_design_and_engineering_skills_are_discoverable(monkeypatch):
    monkeypatch.setattr(m,"client_capabilities",lambda:{"scopes":["context:read"]})
    for name in ("claude-design","popular-web-designs","systematic-debugging","dogfood","humanizer","coneale-project-audit","coneale-branch-finish","coneale-motion-design"):
        rows=m.discover_addons(name)["addons"]
        assert any(row["id"]==name and "read_shared_skill" in row["tools"] for row in rows)
        assert m.read_shared_skill(name)["text"].startswith("---")
    assert any(row["id"] == "beeper-cli" for row in m.discover_addons("Oracle Beeper CLI messaging")["addons"])
    beeper_skill=m.read_shared_skill("beeper-cli")
    assert "search_chats" in beeper_skill["text"] and "beeper:write" in beeper_skill["text"]
    import hashlib
    for name in ("claude-design","popular-web-designs","systematic-debugging","dogfood","humanizer"):
        info=json.loads(m.read_shared_skill(name,"UPSTREAM.json")["text"])
        content=(ROOT/"pai_mcp/shared_skills"/name/"reference/upstream.md").read_bytes()
        assert hashlib.sha256(content).hexdigest()==info["sha256"]
        assert hashlib.sha1(b"blob "+str(len(content)).encode()+b"\0"+content).hexdigest()==info["blob"]
