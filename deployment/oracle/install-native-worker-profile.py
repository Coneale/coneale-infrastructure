#!/usr/bin/env python3
"""Install the native routing profile as the existing gateway user, not root."""
import argparse, importlib.util, os, pathlib, re, shutil, stat, subprocess, sys, tempfile, time
P=pathlib.Path
_SAFE_STATUS_LINE=re.compile(r"CONEALE_NATIVE_(?:STAGE stage=[a-zA-Z0-9_-]{1,48}|FAILURE stage=[a-zA-Z0-9_-]{1,48} category=[a-zA-Z0-9_-]{1,64} status=[0-9]{1,3}|ROLLBACK status=(?:verified|failed)(?: stage=[a-zA-Z0-9_-]{1,48})?)$")
_STATUS_FILE=os.environ.get("CONEALE_NATIVE_STATUS_FILE","")
_CURRENT_STAGE="python-entry"
_FAILURE_REPORTED=False
def _emit_marker(line, stream=None):
    """Write a fixed-format, secret-free marker to the parent handoff."""
    print(line,file=stream or sys.stdout,flush=True)
    if not _STATUS_FILE or not _SAFE_STATUS_LINE.fullmatch(line):return
    try:
        path=P(_STATUS_FILE)
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or path.is_symlink():return
        fd=os.open(path,os.O_WRONLY|os.O_APPEND|getattr(os,"O_NOFOLLOW",0))
        try:
            current=os.fstat(fd)
            if not stat.S_ISREG(current.st_mode) or current.st_size>4096:return
            os.write(fd,(line+"\n").encode("ascii"))
        finally:os.close(fd)
    except OSError:
        pass
def _stage(name):
    global _CURRENT_STAGE
    _CURRENT_STAGE=name
    _emit_marker("CONEALE_NATIVE_STAGE stage="+name)
_stage("python-entry")
import yaml
ROOT=P(__file__).resolve().parents[2]
PROFILE=P.home()/".hermes-pi"
NATIVE=P.home()/".hermes/hermes-agent"
SERVICE="hermes-gateway-oracle.service"
MARK="<!-- coneale-worker-routing-v3 -->"
END="<!-- /coneale-worker-routing-v3 -->"
LEGACY_MARK="<!-- coneale-worker-routing-v2 -->"
LEGACY_END="<!-- /coneale-worker-routing-v2 -->"
REQUIRED={"list_nodes","get_task","submit_task","discover_addons","browser_start","browser_action","desktop_action","desktop_result","read_shared_skill","study_prepare_sources"}
RUNTIME_PROFILE_CHECK="""from pathlib import Path
from ruamel.yaml import YAML
from hermes_cli.tools_config import _get_platform_tools
c=YAML(typ='safe').load((Path.home()/'.hermes-pi/config.yaml').read_text())
sets=_get_platform_tools(c,'telegram')
def require(check, condition):
    if not condition:
        raise SystemExit('CONEALE_PROFILE_CHECK_FAILURE check='+check)
require('toolsets_enabled', not sets & set(c['agent']['disabled_toolsets']))
require('personal_ai_enabled', 'personal_ai' in sets or 'mcp-personal_ai' in sets)
require('delegation_enabled', 'delegation' in sets or 'mcp-delegation' in sets)
require('auto_resume_enabled', c.get('delegation',{}).get('auto_resume') is True)
from gateway.display_config import resolve_display_setting
require('reasoning_suppressed', resolve_display_setting(c,'telegram','show_reasoning') is False)
require('interim_messages_suppressed', resolve_display_setting(c,'telegram','interim_assistant_messages') is False)
require('tool_progress_configured', resolve_display_setting(c,'telegram','tool_progress') == 'new')
print('Telegram resolved toolsets:', ', '.join(sorted(sets)))
"""
def merge_soul(original,guide):
    for mark,end in ((MARK,END),(LEGACY_MARK,LEGACY_END)):
        if mark in original:
            if original.count(mark)!=1 or original.count(end)!=1:raise ValueError("Ambiguous routing markers")
            a=original.index(mark);b=original.index(end,a)+len(end)
            return original[:a]+guide.strip()+original[b:]
        if end in original:raise ValueError("Unmatched routing marker")
    first,sep,rest=original.partition("\n")
    return first+sep+"\n"+guide.strip()+"\n"+rest
def checked(p,profile):
    if not p.resolve().is_relative_to(profile.resolve()) or any(q.is_symlink() for q in (p,*p.parents) if q.is_relative_to(profile)):
        raise RuntimeError("Unexpected profile path: "+str(p))
    if p.exists():
        st=p.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid():raise RuntimeError("Unexpected file: "+str(p))
        return True
    return False
def plan(profile):
    config=profile/"config.yaml";soul=profile/"SOUL.md"
    assert checked(config,profile) and checked(soul,profile),"Existing native profile required"
    spec=importlib.util.spec_from_file_location("policy",ROOT/"deployment/oracle/worker-only-native-config.py")
    policy=importlib.util.module_from_spec(spec);spec.loader.exec_module(policy)
    settings=policy.worker_config(yaml.safe_load(config.read_text()))
    files={config:yaml.safe_dump(settings,sort_keys=False,allow_unicode=True),soul:merge_soul(soul.read_text(),(ROOT/"integrations/hermes/worker-routing.md").read_text())}
    for name in ("worker-routing","browser-workflow","shared-context"):
        files[profile/"skills"/name/"SKILL.md"]=(ROOT/"integrations/hermes/skills"/name/"SKILL.md").read_text()
    for name in ("study-notes","video-production"):
        files[profile/"skills"/name/"SKILL.md"]=(ROOT/"pai_mcp/shared_skills"/name/"SKILL.md").read_text()+"\nOn Oracle read shared references through Personal AI MCP read_shared_skill and run all worker scripts remotely.\n"
    for p in files:checked(p,profile)
    return files,settings
def atomic(p,data):
    p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".native-profile-",dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
_SAFE_CHECK=re.compile(r"CONEALE_PROFILE_CHECK_FAILURE check=([a-z0-9_]{1,48})")
_SAFE_MODULE=re.compile(r"No module named ['\"]([A-Za-z0-9_.-]{1,80})['\"]")
def _failure(stage,category,status):
    global _FAILURE_REPORTED
    # The root installer captures this fixed-format record. Never include argv,
    # profile contents, stdout, stderr, or environment values in deployment logs.
    safe_stage=re.sub(r"[^a-zA-Z0-9_-]","_",stage)[:48]
    safe_category=re.sub(r"[^a-zA-Z0-9_-]","_",category)[:64]
    _emit_marker(f"CONEALE_NATIVE_FAILURE stage={safe_stage} category={safe_category} status={int(status)}",sys.stderr)
    _FAILURE_REPORTED=True

def run(args,*,stage="native-command",retries=1,retry_delay=1,**kw):
    if not 1<=retries<=3 or not 0<=retry_delay<=5:
        raise ValueError("Unsafe native command retry policy")
    for attempt in range(1,retries+1):
        try:
            r=subprocess.run(args,capture_output=True,text=True,**kw)
        except subprocess.TimeoutExpired:
            if attempt<retries:
                print(f"CONEALE_NATIVE_RETRY stage={stage} attempt={attempt}/{retries} category=timeout",file=sys.stderr,flush=True)
                time.sleep(retry_delay*attempt)
                continue
            _failure(stage,"timeout",124)
            raise RuntimeError(f"Native step {stage} timed out") from None
        except OSError:
            # Keep exception text out: it may contain local paths or data.
            _failure(stage,"spawn_error",127)
            raise RuntimeError(f"Native step {stage} could not start") from None
        if not r.returncode:
            return r.stdout
        if attempt<retries:
            print(f"CONEALE_NATIVE_RETRY stage={stage} attempt={attempt}/{retries} category=command_exit",file=sys.stderr,flush=True)
            time.sleep(retry_delay*attempt)
            continue
        category="command_exit"
        check=_SAFE_CHECK.search(r.stderr)
        module=_SAFE_MODULE.search(r.stderr)
        if check:
            category="profile_check_"+check.group(1)
        elif module:
            category="missing_module_"+module.group(1).replace(".","_").replace("-","_")
        _failure(stage,category,r.returncode)
        raise RuntimeError(f"Native step {stage} failed (status {r.returncode})")
    raise AssertionError("bounded retry loop exhausted")
def verify():
    env=dict(os.environ,HERMES_HOME=str(PROFILE))
    print(run([str(NATIVE/".venv/bin/python"),"-c",RUNTIME_PROFILE_CHECK],env=env,cwd=NATIVE,timeout=20,stage="runtime-profile-check").strip())
    report=run([str(P.home()/".local/bin/hermes"),"mcp","test","personal_ai"],env=env,timeout=45,stage="mcp-discovery",retries=3,retry_delay=2)
    found={n for n in REQUIRED if re.search(r"(?m)^\s*"+re.escape(n)+r"\s+",report)}
    if REQUIRED-found:
        _failure("mcp-discovery","missing_required_tools",1)
        raise RuntimeError("Native MCP required tools are missing: "+", ".join(sorted(REQUIRED-found)))
    print("Native MCP connected; required tools:",", ".join(sorted(found)))

def wait_gateway_active(*,stage="gateway-active-check",attempts=10,delay=1):
    if not 1<=attempts<=15 or not 0<=delay<=3:
        raise ValueError("Unsafe gateway health retry policy")
    last_status=1
    for attempt in range(1,attempts+1):
        try:
            result=subprocess.run(["systemctl","--user","is-active",SERVICE],capture_output=True,text=True,timeout=8)
        except (OSError,subprocess.TimeoutExpired):
            if attempt<attempts:
                print(f"CONEALE_NATIVE_RETRY stage={stage} attempt={attempt}/{attempts} category=systemd_check",file=sys.stderr,flush=True)
                time.sleep(delay)
                continue
            _failure(stage,"systemd_check",124)
            raise RuntimeError("Native gateway health check could not complete") from None
        last_status=result.returncode
        if result.returncode==0 and result.stdout.strip()=="active":
            return
        if attempt<attempts:
            print(f"CONEALE_NATIVE_RETRY stage={stage} attempt={attempt}/{attempts} category=not_active",file=sys.stderr,flush=True)
            time.sleep(delay)
    _failure(stage,"service_not_active",last_status)
    raise RuntimeError("Native gateway did not become active")

def main():
    _stage("argument-parse")
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument("--apply",action="store_true");parser.add_argument("--release",default="");args=parser.parse_args()
    if args.release and not re.fullmatch(r"[0-9a-f]{40}",args.release):raise SystemExit("Invalid reviewed release")
    _stage("identity-check")
    if os.getuid()==0 or run(["hostname","-s"],stage="identity-check").strip()!="hermes-network-vnic":raise SystemExit("Run as the native Oracle gateway user")
    _stage("profile-planning")
    files,settings=plan(PROFILE)
    print("Configured Telegram toolsets:",", ".join(settings["platform_toolsets"]["telegram"]))
    if not args.apply:return
    _stage("gateway-state")
    state=subprocess.run(["systemctl","--user","is-active",SERVICE],capture_output=True,text=True)
    if state.returncode not in (0,3):
        _failure("gateway-state","systemctl_state_unknown",state.returncode)
        raise RuntimeError("Could not determine native gateway state")
    was_active=state.returncode==0 and state.stdout.strip()=="active"
    # The maintenance executor's systemd sandbox grants write access only to
    # the existing native profile subtree, while keeping the rest of /home
    # read-only. Store rollback snapshots inside that same private subtree.
    _stage("backup-creation")
    base=PROFILE/".coneale-profile-backups";base.mkdir(mode=0o700,parents=True,exist_ok=True)
    backup=P(tempfile.mkdtemp(prefix="rollback-",dir=base));before={}
    for p in files:
        before[p]=p.read_bytes() if checked(p,PROFILE) else None
        if before[p] is not None:
            dst=backup/p.relative_to(PROFILE);dst.parent.mkdir(mode=0o700,parents=True,exist_ok=True);shutil.copy2(p,dst)
    print("Private rollback backup:",backup,flush=True)
    restarted=False
    try:
        _stage("profile-write")
        for p,content in files.items():atomic(p,content.encode())
        _stage("profile-verification")
        verify()
        if was_active:
            restarted=True
            _stage("gateway-restart")
            run(["systemctl","--user","restart",SERVICE],timeout=45,stage="gateway-restart")
            _stage("gateway-health")
            wait_gateway_active()
            print("Native continuation profile applied; gateway restarted and active.",flush=True)
        else:
            print("Native continuation profile installed and verified; gateway was stopped and remains stopped.",flush=True)
        if args.release:
            gateway="active" if was_active else "stopped"
            print(f"CONEALE_NATIVE_PROFILE status=installed release={args.release} gateway={gateway}",flush=True)
    except BaseException:
        rollback_stage="restore_files"
        try:
            for p,content in before.items():
                if content is not None:atomic(p,content)
                elif p.exists():p.unlink()
            if any((p.read_bytes() if p.exists() else None)!=content for p,content in before.items()):
                raise RuntimeError("Rollback file verification failed")
            if restarted:
                rollback_stage="restart_prior_gateway"
                run(["systemctl","--user","restart",SERVICE],timeout=45,stage="rollback-gateway-restart")
                rollback_stage="verify_prior_gateway"
                wait_gateway_active(stage="rollback-gateway-health",attempts=10,delay=1)
            _emit_marker("CONEALE_NATIVE_ROLLBACK status=verified",sys.stderr)
        except BaseException:
            _emit_marker(f"CONEALE_NATIVE_ROLLBACK status=failed stage={rollback_stage}",sys.stderr)
            raise
        raise
if __name__=="__main__":
    try:
        main()
    except BaseException as exc:
        if not _FAILURE_REPORTED:
            status=exc.code if isinstance(exc,SystemExit) and isinstance(exc.code,int) else (0 if isinstance(exc,SystemExit) else 1)
            if status:
                category=re.sub(r"[^a-zA-Z0-9_-]","_",type(exc).__name__.lower())[:64]
                _failure(_CURRENT_STAGE,category,status)
        raise
