from fastapi.testclient import TestClient
import pytest

def test_owner_maintenance_requires_telegram_bridge_and_runs_exact_approved_release(tmp_path,monkeypatch):
    from control_plane.storage import get_store
    from personal_ai_api.auth import middleware
    from personal_ai_api.server.app import app
    monkeypatch.setenv("PAI_DB_PATH",str(tmp_path/"owner-maintenance.sqlite3"))
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN","fixture-admin")
    store=get_store()
    monkeypatch.setattr(middleware.token_manager,"store",store)
    token=store.issue_token("fixture-deployer","external-brain","owner",{"deploy:execute"})
    denied=store.issue_token("fixture-reader","external-brain","owner",{"nodes:read"})
    hdr={"Authorization":"Bearer "+token}
    admin={"Authorization":"Bearer fixture-admin"}
    request={"target_node":"oracle","operation":"owner_maintenance","payload":{"action":"deploy_hermes_control_plane","release":"a"*40}}
    with TestClient(app) as c:
        assert c.post("/v1/tasks",headers={"Authorization":"Bearer "+denied},json=request).status_code==403
        for bad in ({**request,"target_node":"pi5"},{**request,"payload":{**request["payload"],"command":"hostname"}},{**request,"payload":{**request["payload"],"release":"main"}}):
            assert c.post("/v1/tasks",headers=hdr,json=bad).status_code==400
        r=c.post("/v1/tasks",headers=hdr,json=request)
        assert r.status_code==202,r.text
        task=r.json(); tid=task["task_id"]
        assert task["status"]=="approval_required" and "owner_approval_url" not in task
        assert "Telegram" in task["approval_message"] and "No authenticator" in task["approval_message"]
        assert task["approval_reason"] and task["approval_consequences"] and task["approval_expires_at"]
        assert c.post(f"/v1/tasks/{tid}/approve",headers=hdr).status_code==403
        approval_client=store.issue_token("owner-approval-bridge-test","admin","owner",{"tasks:approve"})
        approval={"Authorization":"Bearer "+approval_client}
        assert c.get("/v1/tasks/owner-overview",headers=hdr).status_code==403
        store.issue_token("native-hermes-test","hermes","owner",{"context:read"})
        store.issue_token("native-no-context","hermes","owner",{"nodes:read"})
        overview=c.get("/v1/tasks/owner-overview",headers=approval).json()
        assert overview["native_connector_clients"]==[{"client_id":"native-hermes-test","client_type":"hermes"}]
        assert overview["pending"]==1
        assert overview["operations"][0]["task_id"]==tid
        assert "payload" not in overview["operations"][0]
        assert c.get(f"/v1/tasks/{tid}/approval-status",headers=hdr).status_code==403
        assert c.get(f"/v1/tasks/{tid}/approval-status",headers=approval).json()["status"]=="approval_required"
        assert c.post(f"/v1/tasks/{tid}/approve",headers=admin).status_code==403
        assert c.post(f"/v1/tasks/{tid}/approve",headers=approval).json()["status"]=="queued"
        assert c.get(f"/v1/tasks/{tid}/approval-status",headers=approval).json()["approved"] is True
        assert store.claim_next_task("oracle") is None
        assert store.claim_next_task("pi5") is None
        assert c.get(f"/v1/tasks/{tid}",headers=hdr).json()["status"]=="queued"
        claimed=store.claim_approved_maintenance()
        assert claimed["task_id"]==tid and claimed["status"]=="running"
        assert store.claim_approved_maintenance() is None
        assert store.finish_task(tid,{"returncode":0,"verification":"health passed"})
        assert c.get(f"/v1/tasks/{tid}",headers=hdr).json()["status"]=="completed"
        assert c.post(f"/v1/tasks/{tid}/cancel",headers=admin).status_code==409
        assert store.verify_audit_chain()


def test_interrupted_maintenance_is_failed_and_not_replayed(tmp_path):
    from control_plane.storage import SQLiteStore
    store=SQLiteStore(str(tmp_path/"interrupted.sqlite3"))
    payload={"action":"deploy_hermes_control_plane","release":"a"*40}
    task={"task_id":"task_"+"1"*24,"target_node":"oracle","operation":"owner_maintenance","payload":payload,"required_scope":"deploy:execute","client_id":"test-owner","user_identity":"owner","requires_approval":True,"approved":True}
    store.create_task(task)
    with store.connect() as db:
        db.execute("UPDATE tasks SET status='running',approved=1,claimed_at='2026-12-05T00:00:00+00:00' WHERE task_id=?",(task["task_id"],))
    assert len(store.fail_interrupted_maintenance())==1
    assert store.get_task(task["task_id"])["status"]=="failed"
    assert store.claim_approved_maintenance() is None


def test_approved_deployment_expires_if_executor_does_not_claim_in_time(tmp_path):
    from control_plane.storage import SQLiteStore
    store=SQLiteStore(str(tmp_path/"expired.sqlite3"))
    task={"task_id":"task_"+"2"*24,"target_node":"oracle","operation":"owner_maintenance","payload":{"action":"deploy_hermes_control_plane","release":"b"*40},"required_scope":"deploy:execute","client_id":"test-owner","user_identity":"owner","requires_approval":True,"approved":True}
    store.create_task(task)
    with store.connect() as db:
        db.execute("UPDATE tasks SET status='queued',approved=1,updated_at='2020-01-01T00:00:00+00:00' WHERE task_id=?",(task["task_id"],))
    assert len(store.expire_approved_maintenance())==1
    assert store.get_task(task["task_id"])["status"]=="expired"
    assert store.claim_approved_maintenance() is None

def test_mcp_only_forwards_bounded_maintenance(monkeypatch):
    from pai_mcp import server as m
    calls=[]
    monkeypatch.setattr(m,"_api",lambda *a,**k: calls.append(a) or {"status":"approval_required"})
    payload={"action":"deploy_hermes_control_plane","release":"a"*40}
    assert m.submit_task("oracle","owner_maintenance",payload)["status"]=="approval_required"
    with pytest.raises(ValueError): m.submit_task("pi5","owner_maintenance",payload)
    with pytest.raises(PermissionError): m.submit_task("oracle","exec",{"argv":["hostname"]})
    assert len(calls)==1


def test_coneale_tasks_deployment_is_bound_to_one_reviewed_artifact(tmp_path,monkeypatch):
    from control_plane.storage import get_store
    from personal_ai_api.auth import middleware
    from personal_ai_api.server.app import app
    monkeypatch.setenv("PAI_DB_PATH",str(tmp_path/"tasks-deployment.sqlite3"))
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN","fixture-admin")
    store=get_store()
    monkeypatch.setattr(middleware.token_manager,"store",store)
    deployer=store.issue_token("fixture-tasks-deployer","external-brain","owner",{"deploy:execute"})
    reader=store.issue_token("fixture-tasks-reader","external-brain","owner",{"nodes:read"})
    headers={"Authorization":"Bearer "+deployer}
    action={
        "action":"deploy_coneale_tasks",
        "repository":"bchbenjamin/coneale-tasks",
        "revision":"c"*40,
        "workflow_run_id":"47332355860",
        "artifact":"coneale-tasks-native-preview-x64",
        "artifact_sha256":"8"*64,
    }
    request={"target_node":"oracle","operation":"owner_maintenance","payload":action}
    with TestClient(app) as client:
        assert client.post("/v1/tasks",headers={"Authorization":"Bearer "+reader},json=request).status_code==403
        bad_requests=(
            {**action,"repository":"attacker/other"},
            {**action,"artifact":"arbitrary.zip"},
            {**action,"revision":"main"},
            {**action,"workflow_run_id":"1;id"},
            {**action,"artifact_sha256":"not-a-digest"},
            {**action,"command":"arbitrary shell"},
        )
        for bad_action in bad_requests:
            bad_request={**request,"payload":bad_action}
            assert client.post("/v1/tasks",headers=headers,json=bad_request).status_code==400
        response=client.post("/v1/tasks",headers=headers,json=request)
        assert response.status_code==202,response.text
        task=response.json()
        assert task["status"]=="approval_required"
        assert action["revision"] in task["approval_reason"]
        assert action["artifact_sha256"] in task["approval_reason"]
        assert "separate Oracle VM" in task["approval_consequences"]
        assert "Approve and Reject buttons" in task["approval_message"]
        assert "No authenticator" in task["approval_message"]
        assert "owner_approval_url" not in task
        assert client.post(f"/v1/tasks/{task['task_id']}/approve",headers=headers).status_code==403
        bridge=store.issue_token("owner-approval-bridge-fixture","admin","owner",{"tasks:approve"})
        approved=client.post(f"/v1/tasks/{task['task_id']}/approve",headers={"Authorization":"Bearer "+bridge})
        assert approved.status_code==200,approved.text
        assert store.get_task(task["task_id"])["status"]=="queued"
        claimed=store.claim_approved_maintenance()
        assert claimed["task_id"]==task["task_id"]
        assert claimed["payload"]==action
        assert store.claim_approved_maintenance() is None


def test_beeper_cli_executor_deployment_is_exact_telegram_approved_release(tmp_path,monkeypatch):
    from control_plane.owner_maintenance import BEEPER_EXECUTOR_ACTION, owner_message, validate_request
    from control_plane.storage import get_store
    from personal_ai_api.auth import middleware
    from personal_ai_api.server.app import app
    monkeypatch.setenv("PAI_DB_PATH",str(tmp_path/"beeper-executor.sqlite3"))
    monkeypatch.setenv("PAI_BOOTSTRAP_TOKEN","fixture-admin")
    store=get_store()
    monkeypatch.setattr(middleware.token_manager,"store",store)
    deployer=store.issue_token("fixture-beeper-deployer","external-brain","owner",{"deploy:execute"})
    headers={"Authorization":"Bearer "+deployer}
    release="d"*40
    payload={"action":BEEPER_EXECUTOR_ACTION,"release":release}
    with pytest.raises(ValueError): validate_request("pi5",payload)
    with pytest.raises(ValueError): validate_request("oracle",{**payload,"command":"arbitrary shell"})
    request={"target_node":"oracle","operation":"owner_maintenance","payload":payload}
    with TestClient(app) as client:
        response=client.post("/v1/tasks",headers=headers,json=request)
        assert response.status_code==202,response.text
        task=response.json()
        assert task["status"]=="approval_required"
        assert release in task["approval_reason"]
        assert "Beeper profile" in task["approval_consequences"]
        assert "No authenticator" in task["approval_message"]
        assert "Telegram" in task["approval_message"]
        bridge=store.issue_token("owner-approval-bridge-beeper-fixture","admin","owner",{"tasks:approve"})
        approval={"Authorization":"Bearer "+bridge}
        assert client.post(f"/v1/tasks/{task['task_id']}/approve",headers=headers).status_code==403
        assert client.post(f"/v1/tasks/{task['task_id']}/approve",headers=approval).status_code==200
        claimed=store.claim_approved_maintenance()
        assert claimed["task_id"]==task["task_id"] and claimed["payload"]==payload
        assert store.claim_approved_maintenance() is None
        assert release in owner_message({"payload":payload})


def test_native_profile_installation_is_an_exact_release_bound_approval(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    from control_plane.owner_maintenance import NATIVE_PROFILE_ACTION, owner_message, validate_request
    release="c"*40
    payload={"action":NATIVE_PROFILE_ACTION,"release":release}
    assert validate_request("oracle",payload)==payload
    for invalid in ({**payload,"command":"id"},{"action":NATIVE_PROFILE_ACTION,"release":"main"}):
        with pytest.raises(ValueError): validate_request("oracle",invalid)
    message=owner_message({"payload":payload})
    assert release in message and "rolls back on failure" in message
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    calls=[]
    monkeypatch.setattr(executor["subprocess"],"run",lambda argv,**kwargs:(calls.append((argv,kwargs)) or SimpleNamespace(
        returncode=0,stdout=f"CONEALE_NATIVE_PROFILE status=installed release={release} gateway=active\n",stderr="")))
    result=executor["install_native_profile"](release,root)
    assert result=={"release":release,"gateway":"active"}
    argv=calls[0][0]
    assert argv[0:4]==["systemd-run","--wait","--pipe","--service-type=exec"]
    assert "--collect" not in argv
    assert "--uid=opc" in argv
    assert "--user" not in argv and not any(value.startswith("--machine=") for value in argv)
    assert "--property=NoNewPrivileges=yes" in argv
    assert "--property=RestrictSUIDSGID=yes" in argv
    assert any(value.startswith("--property=ReadWritePaths=/home/opc/.hermes-pi ") for value in argv)
    assert "--property=MemoryMax=192M" in argv
    assert argv[-3:]==["--apply","--release",release]
    assert "--setenv=PYTHONDONTWRITEBYTECODE=1" in argv
    assert "--setenv=PYTHONUNBUFFERED=1" in argv
    assert "runuser" not in argv and "bash" not in argv
    readable_installer=Path(argv[argv.index("/usr/bin/python3")+1])
    assert readable_installer.name=="install-native-worker-profile.py"
    assert not readable_installer.exists(), "temporary reviewed installer inputs must be removed"
    monkeypatch.setattr(executor["subprocess"],"run",lambda *a,**k:SimpleNamespace(
        returncode=0,stdout="CONEALE_NATIVE_PROFILE status=installed release="+"d"*40+" gateway=active\n",stderr=""))
    with pytest.raises(RuntimeError,match="completion evidence"):
        executor["install_native_profile"](release,root)
    marker="CONEALE_NATIVE_FAILURE stage=runtime-profile-check category=spawn_error status=127"
    monkeypatch.setattr(executor["subprocess"],"run",lambda *a,**k:SimpleNamespace(
        returncode=1,stdout=marker+"\n",stderr=""))
    with pytest.raises(RuntimeError,match="runtime-profile-check") as error:
        executor["install_native_profile"](release,root)
    assert error.value.rollback_status=="unverified"
    assert error.value.diagnostics["native_failure_category"]=="spawn_error"


def test_native_profile_unit_failure_records_only_allowlisted_systemd_status(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    release="e"*40
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    calls=[]
    def fake_run(argv,**kwargs):
        calls.append((argv,kwargs))
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=1,stdout="private output token=do-not-save\n",
                                   stderr="provider path /private/profile.yaml token=do-not-save")
        if "show" in argv:
            return SimpleNamespace(returncode=0,
                stdout="Result=oom-kill\nExecMainCode=2\nExecMainStatus=9\n",stderr="")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    with pytest.raises(RuntimeError,match="systemd oom-kill") as error:
        executor["install_native_profile"](release,root)
    assert error.value.rollback_status=="unverified"
    assert error.value.diagnostics=={
        "native_failure_stage":"user_manager_unit",
        "native_failure_category":"oom-kill",
        "native_failure_status":"9",
        "native_failure_systemd_code":"2",
        "native_failure_output_captured":"yes",
        "native_failure_marker_captured":"no",
        "native_failure_diagnostic":"child_output_unclassified",
    }
    assert "token=do-not-save" not in str(error.value)
    assert ["systemctl","show"]==calls[1][0][:2]
    assert "reset-failed" in calls[2][0]


def test_native_profile_uses_private_status_channel_when_systemd_pipe_is_empty(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    def fake_run(argv,**kwargs):
        if argv[0]=="systemd-run":
            status=next(value.split("=",2)[2] for value in argv if value.startswith("--setenv=CONEALE_NATIVE_STATUS_FILE="))
            Path(status).write_text(
                "CONEALE_NATIVE_STAGE stage=profile-verification\n"
                "CONEALE_NATIVE_FAILURE stage=profile-verification category=profile_check_auto_resume_enabled status=1\n"
                "CONEALE_NATIVE_ROLLBACK status=verified\n",encoding="ascii")
            return SimpleNamespace(returncode=1,stdout="",stderr="sensitive output omitted")
        raise AssertionError("failure markers must avoid an unnecessary systemd inspection")
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    with pytest.raises(RuntimeError,match="profile-verification.*profile_check_auto_resume_enabled") as error:
        executor["install_native_profile"]("f"*40,root)
    assert error.value.rollback_status=="verified"
    assert error.value.diagnostics["native_failure_stage"]=="profile-verification"
    assert error.value.diagnostics["native_rollback_status"]=="verified"
    assert "sensitive output" not in str(error.value)


def test_native_profile_user_manager_start_error_is_categorized_without_raw_stderr(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    calls=[]
    def fake_run(argv,**kwargs):
        calls.append((argv,kwargs))
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=1,stdout="",stderr="Failed to connect to bus: private-token-value")
        return SimpleNamespace(returncode=1,stdout="",stderr="not found")
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    with pytest.raises(RuntimeError,match="user_manager_unavailable") as error:
        executor["install_native_profile"]("e"*40,root)
    assert error.value.diagnostics["native_failure_category"]=="user_manager_unavailable"
    assert error.value.diagnostics["native_failure_status"]=="1"
    assert "private-token-value" not in str(error.value)
    assert executor["native_launcher_diagnostic"]("Remote peer disconnected")=="remote_peer_disconnected"


def test_native_profile_retries_only_when_transient_unit_never_started(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    monkeypatch.setattr(executor["time"],"sleep",lambda _:None)
    calls=[]
    def fake_run(argv,**kwargs):
        calls.append(argv)
        if argv[0]=="systemd-run" and sum(x[0]=="systemd-run" for x in calls)==1:
            return SimpleNamespace(returncode=1,stdout="",stderr=
                "Failed to start transient service unit: Transport endpoint is not connected")
        if argv[0]=="systemctl" and "show" in argv:
            return SimpleNamespace(returncode=0,stdout=
                "LoadState=loaded\nExecMainStartTimestamp=n/a\nExecMainPID=0\n",stderr="")
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=0,stdout=
                "CONEALE_NATIVE_PROFILE status=installed release="+"a"*40+" gateway=active\n",stderr="")
        if "reset-failed" in argv:
            return SimpleNamespace(returncode=0,stdout="",stderr="")
        raise AssertionError(argv)
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    assert executor["install_native_profile"]("a"*40,root)=={"release":"a"*40,"gateway":"active"}
    units=[next(v.split("=",1)[1] for v in argv if v.startswith("--unit="))
           for argv in calls if argv[0]=="systemd-run"]
    assert len(units)==2 and units[0]!=units[1]


def test_native_profile_retries_connection_reset_only_when_unit_never_started(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    monkeypatch.setattr(executor["time"],"sleep",lambda _:None)
    calls=[]
    def fake_run(argv,**kwargs):
        calls.append(argv)
        if argv[0]=="systemd-run" and sum(x[0]=="systemd-run" for x in calls)==1:
            return SimpleNamespace(returncode=1,stdout="",stderr=
                "Failed to start transient service unit: Connection reset by peer")
        if argv[0]=="systemctl" and "show" in argv:
            return SimpleNamespace(returncode=0,stdout=
                "LoadState=not-found\nExecMainStartTimestamp=n/a\nExecMainPID=0\n",stderr="")
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=0,stdout=
                "CONEALE_NATIVE_PROFILE status=installed release="+"a"*40+" gateway=active\n",stderr="")
        if "reset-failed" in argv:
            return SimpleNamespace(returncode=0,stdout="",stderr="")
        raise AssertionError(argv)
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    assert executor["install_native_profile"]("a"*40,root)=={"release":"a"*40,"gateway":"active"}
    units=[next(v.split("=",1)[1] for v in argv if v.startswith("--unit="))
           for argv in calls if argv[0]=="systemd-run"]
    assert len(units)==2 and units[0]!=units[1]
    assert executor["native_launcher_diagnostic"]("Connection reset by peer")=="connection_reset_by_peer"


def test_native_profile_does_not_retry_ambiguous_transport_after_unit_started(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    monkeypatch.setattr(executor["time"],"sleep",lambda _:None)
    calls=[]
    def fake_run(argv,**kwargs):
        calls.append(argv)
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=1,stdout="",stderr=
                "Failed to start transient service unit: Transport endpoint is not connected")
        if "show" in argv and "LoadState" in " ".join(argv):
            return SimpleNamespace(returncode=0,stdout=
                "LoadState=loaded\nExecMainStartTimestamp=Mon 2026-12-15 03:00:00 UTC\nExecMainPID=123\n",stderr="")
        if "show" in argv:
            return SimpleNamespace(returncode=0,stdout="Result=success\nExecMainCode=0\nExecMainStatus=1\n",stderr="")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    with pytest.raises(RuntimeError): executor["install_native_profile"]("b"*40,root)
    assert sum(argv[0]=="systemd-run" for argv in calls)==1


def test_native_profile_retries_when_user_manager_is_disconnected_before_start(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    monkeypatch.setattr(executor["time"],"sleep",lambda _:None)
    calls=[]
    def fake_run(argv,**kwargs):
        calls.append(argv)
        if argv[0]=="systemd-run" and sum(x[0]=="systemd-run" for x in calls)==1:
            return SimpleNamespace(returncode=1,stdout="",stderr=
                "Failed to start transient service unit: Transport endpoint is not connected")
        if argv[0]=="systemctl" and "show" in argv:
            return SimpleNamespace(returncode=1,stdout="",stderr=
                "Failed to start transient service unit: Remote peer disconnected")
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=0,stdout=
                "CONEALE_NATIVE_PROFILE status=installed release="+"c"*40+" gateway=stopped\n",stderr="")
        if "reset-failed" in argv:
            return SimpleNamespace(returncode=0,stdout="",stderr="")
        raise AssertionError(argv)
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    assert executor["install_native_profile"]("c"*40,root)=={"release":"c"*40,"gateway":"stopped"}
    assert sum(argv[0]=="systemd-run" for argv in calls)==2


def test_native_profile_child_import_error_is_sanitized(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    calls=[]
    def fake_run(argv,**kwargs):
        calls.append(argv)
        if argv[0]=="systemd-run":
            stderr="Traceback (most recent call last):\nModuleNotFoundError: No module named 'ruamel.yaml'; token=never-store"
            return SimpleNamespace(returncode=1,stdout="",stderr=stderr)
        if "show" in argv:
            return SimpleNamespace(returncode=0,stdout="Result=success\nExecMainCode=0\nExecMainStatus=1\n",stderr="")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    with pytest.raises(RuntimeError,match="python_module_missing") as error:
        executor["install_native_profile"]("e"*40,root)
    assert error.value.diagnostics["native_failure_category"]=="python_module_missing"
    assert error.value.diagnostics["native_failure_module"]=="ruamel_yaml"
    assert error.value.diagnostics["native_failure_exception"]=="ModuleNotFoundError"
    assert "never-store" not in str(error.value)


def test_success_result_with_nonzero_exit_is_not_reported_as_success(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    def fake_run(argv,**kwargs):
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=1,stdout="",stderr="")
        if "show" in argv:
            return SimpleNamespace(returncode=0,stdout="Result=success\nExecMainCode=0\nExecMainStatus=1\n",stderr="")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    with pytest.raises(RuntimeError,match="child_exit_without_diagnostic") as error:
        executor["install_native_profile"]("e"*40,root)
    assert error.value.diagnostics["native_failure_category"]=="child_exit_without_diagnostic"
    assert error.value.diagnostics["native_failure_status"]=="1"
    assert error.value.diagnostics["native_failure_output_captured"]=="no"
    assert error.value.diagnostics["native_failure_marker_captured"]=="no"


@pytest.mark.parametrize(("output","category"),[
    ("Failed to start transient service unit: Unit foo.service failed with result 'exit-code'. token=never-store /private/file", "transient_start_failed"),
    ("/usr/bin/python3: can't open file '/run/private/script.py': [Errno 2]", "child_script_unavailable"),
    ("Permission denied: private path", "child_permission_denied"),
    ("No such file or directory: private path", "child_path_unavailable"),
    ("ModuleNotFoundError: No module named 'ruamel.yaml'", "python_module_missing"),
])
def test_native_child_startup_diagnostic_is_classified_without_persisting_output(monkeypatch,tmp_path,output,category):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    def fake_run(argv,**kwargs):
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=1,stdout="",stderr=output)
        if "show" in argv:
            return SimpleNamespace(returncode=0,stdout="Result=success\nExecMainCode=0\nExecMainStatus=1\n",stderr="")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    with pytest.raises(RuntimeError,match=category) as error:
        executor["install_native_profile"]("e"*40,root)
    assert error.value.diagnostics["native_failure_category"]==category
    assert error.value.diagnostics["native_failure_output_captured"]=="yes"
    assert error.value.diagnostics["native_failure_marker_captured"]=="no"
    assert output not in str(error.value)
    if category=="transient_start_failed":
        assert error.value.diagnostics["native_failure_operation"]=="systemd-run-uid-system-unit"
        assert error.value.diagnostics["native_failure_launcher_reason"]=="unit_exit_code"
        assert error.value.diagnostics["native_failure_launcher_message"].startswith("Failed to start transient service unit:")
        assert "token=<redacted>" in error.value.diagnostics["native_failure_launcher_message"]
        assert "/private/file" not in error.value.diagnostics["native_failure_launcher_message"]
        assert error.value.diagnostics["native_failure_unit"].startswith("coneale-native-profile-")


def test_native_profile_records_last_flushed_stage_without_raw_output(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    def fake_run(argv,**kwargs):
        if argv[0]=="systemd-run":
            return SimpleNamespace(returncode=1,
                stdout="CONEALE_NATIVE_STAGE stage=profile-planning\nprivate-profile-data",
                stderr="token=never-store")
        if "show" in argv:
            return SimpleNamespace(returncode=0,
                stdout="Result=success\nExecMainCode=0\nExecMainStatus=1\n",stderr="")
        return SimpleNamespace(returncode=0,stdout="",stderr="")
    monkeypatch.setattr(executor["subprocess"],"run",fake_run)
    with pytest.raises(RuntimeError,match="stage profile-planning") as error:
        executor["install_native_profile"]("e"*40,root)
    assert error.value.diagnostics["native_failure_last_stage"]=="profile-planning"
    assert error.value.diagnostics["native_failure_category"]=="child_output_unclassified"
    assert "private-profile-data" not in str(error.value)
    assert "never-store" not in str(error.value)


def test_native_profile_staged_inputs_are_readable_but_not_writable_by_gateway_user(tmp_path, monkeypatch):
    import runpy
    import stat
    import os
    from pathlib import Path
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["prepare_native_profile_inputs"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    accessible,installer,status_file=executor["prepare_native_profile_inputs"](root)
    try:
        assert stat.S_IMODE(accessible.stat().st_mode)==0o711
        for relative in executor["NATIVE_PROFILE_INPUTS"]:
            copied=accessible/relative
            assert copied.is_file() and not copied.is_symlink()
            assert stat.S_IMODE(copied.stat().st_mode)==0o644
            parent=copied.parent
            while parent != accessible:
                assert stat.S_IMODE(parent.stat().st_mode)==0o755
                parent=parent.parent
        assert stat.S_IMODE(installer.stat().st_mode)==0o644
        assert stat.S_IMODE(status_file.stat().st_mode)==(0o200 if os.geteuid()==0 else 0o600)
        assert status_file.stat().st_uid==os.geteuid()
        assert installer.name=="install-native-worker-profile.py"
    finally:
        import shutil
        shutil.rmtree(accessible)


def test_native_installer_spawn_error_is_sanitized(monkeypatch, tmp_path):
    import runpy
    from pathlib import Path
    root=Path(__file__).resolve().parents[2]
    executor=runpy.run_path(str(root/"deployment/oracle/maintenance-executor.py"))
    monkeypatch.setitem(executor["install_native_profile"].__globals__,"NATIVE_INPUT_ROOT",tmp_path/"handoff")
    def fail(*args,**kwargs):
        raise PermissionError("private staging path /secret")
    monkeypatch.setattr(executor["subprocess"],"run",fail)
    with pytest.raises(RuntimeError,match="spawn_or_access_error") as error:
        executor["install_native_profile"]("a"*40,root)
    assert "/secret" not in str(error.value)
    assert error.value.rollback_status=="unverified"
