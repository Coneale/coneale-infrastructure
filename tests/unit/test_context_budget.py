from control_plane.storage import SQLiteStore

def test_context_prefers_specific_relevance(tmp_path):
    s=SQLiteStore(str(tmp_path/"context.db"))
    wanted=s.add_document("STQA activity report","ChangeHRM Postman screenshots pending","academic")
    for i in range(15):
        s.add_document("Infrastructure repair "+str(i),"Report pending deployment and context fixes","infra")
    assert s.query_context("STQA activity report ChangeHRM Postman screenshots",3)[0]["document_id"]==wanted
    assert s.query_context("% _",3)==[]

def test_context_search_is_bounded(tmp_path):
    s=SQLiteStore(str(tmp_path/"context.db"))
    for i in range(20):s.add_document("Study "+str(i),"study "*3000,"test")
    rows=s.query_context("study",50)
    assert len(rows) == 6
    assert s.query_context("study", 2) == rows[:2]
    assert all("body" not in row for row in rows)
    assert all(len(r["snippet"])<=600 for r in rows)

def test_workflow_revision_and_isolation(tmp_path):
    import json
    import pytest
    s=SQLiteStore(str(tmp_path/"workflow.db"))
    record={"visibility":"client_private","objective":"STQA report","status":"running","completed":["draft"],"next_action":"capture test evidence","references":["drive:file-id"],"task_ids":[],"revision":0}
    first=s.save_workflow("client-a","owner","stqa-report",record)
    assert first["revision"]==1
    assert s.get_workflow("client-a","owner","stqa-report")["record"]["revision"]==1
    assert s.get_workflow("client-b","owner","stqa-report") is None
    assert all(row["document_id"] != first["document_id"] for row in s.query_context("STQA report"))
    with pytest.raises(ValueError):s.save_workflow("client-a","owner","stqa-report",record)
    record["revision"]=1;record["status"]="blocked"
    second=s.save_workflow("client-a","owner","stqa-report",record)
    assert second["document_id"]==first["document_id"]
    assert json.loads(s.get_document(first["document_id"])["body"])["status"]=="blocked"
    record["revision"]=0
    other=s.save_workflow("client-b","owner","stqa-report",record)
    assert other["document_id"]!=first["document_id"]
    assert s.get_workflow("client-a","owner","stqa-report")["record"]["status"]=="blocked"
    huge={"revision":0,"objective":"large","status":"running","completed":["x"*1000]*50,"pending":["y"*1000]*50}
    with pytest.raises(ValueError,match="64 KB"):
        s.save_workflow("client-a","owner","large",huge)
