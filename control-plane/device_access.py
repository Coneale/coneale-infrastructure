"""Owner-managed device access policy and Tailscale inventory parsing."""
from __future__ import annotations
import hashlib, re
from typing import Any
ACCESS_LEVELS={"blocked","restricted","full"}
DEVICE_ROLES={"unassigned","execution","project","restricted_device","control_plane"}
PRIVILEGE_PROFILES={"none","limited","full"}
def tailscale_device_id(node_key:str)->str:
    if not isinstance(node_key,str) or not node_key.strip(): raise ValueError("Missing stable Tailscale node key")
    return "ts_"+hashlib.sha256(node_key.encode()).hexdigest()[:24]
def parse_tailscale_status(payload:Any)->list[dict[str,Any]]:
    if not isinstance(payload,dict) or not isinstance(payload.get("Self"),dict): raise ValueError("Invalid Tailscale status document")
    peers=payload.get("Peer", {})
    if peers is None: peers={}
    if not isinstance(peers,dict): raise ValueError("Invalid Tailscale peer inventory")
    devices=[]
    for is_self,raw in [(True,payload["Self"]),*[(False,v) for v in peers.values()]]:
        if not isinstance(raw,dict): continue
        key=raw.get("PublicKey") or raw.get("NodeKey")
        if not isinstance(key,str) or not key: continue
        ips=raw.get("TailscaleIPs") or ([raw["TailscaleIP"]] if raw.get("TailscaleIP") else [])
        ips=[ip for ip in ips if isinstance(ip,str) and re.fullmatch(r"[0-9a-fA-F:.%]+",ip)]
        devices.append({"device_id":tailscale_device_id(key),"hostname":str(raw.get("HostName") or raw.get("DNSName") or "unknown")[:255],"dns_name":str(raw.get("DNSName") or "")[:255],"os":str(raw.get("OS") or "unknown")[:80],"tailscale_ips":ips,"online":bool(raw.get("Online",is_self)),"last_seen":raw.get("LastSeen"),"is_self":is_self,"source":"tailscale"})
    return devices
def validate_device_policy(p:dict[str,Any],*,is_control_plane:bool=False)->dict[str,Any]:
    if not isinstance(p,dict): raise ValueError("Device policy must be an object")
    level,role=p.get("access_level"),p.get("device_role","unassigned")
    execution,privilege=p.get("execution_enabled",False),p.get("privilege_profile","none")
    if level not in ACCESS_LEVELS: raise ValueError("Invalid access_level")
    if role not in DEVICE_ROLES: raise ValueError("Invalid device_role")
    if not isinstance(execution,bool): raise ValueError("execution_enabled must be boolean")
    if privilege not in PRIVILEGE_PROFILES: raise ValueError("Invalid privilege_profile")
    if is_control_plane or role=="control_plane":
        if level!="blocked" or execution or privilege!="none": raise ValueError("Control-plane devices are permanently blocked")
    if level=="blocked" and (execution or privilege!="none"): raise ValueError("Blocked devices cannot execute or elevate")
    if execution and (level=="blocked" or role!="execution"): raise ValueError("Execution requires an allowed execution-role device")
    if privilege=="full" and level!="full": raise ValueError("Full privilege requires full device access")
    return {"access_level":level,"device_role":role,"execution_enabled":execution,"privilege_profile":privilege}
def access_decision(policy:dict[str,Any]|None,*,privileged:bool=False)->tuple[bool,str]:
    if not policy or policy.get("access_level","blocked")=="blocked": return False,"device_access_blocked_or_unassigned"
    if privileged and policy.get("privilege_profile","none")!="full": return False,"generic_privileged_access_requires_full_profile"
    return True,"allowed"

def capability_decision(policy:dict[str,Any]|None,capability:str)->tuple[bool,str]:
    if not policy or policy.get("access_level","blocked")=="blocked": return False,"device_access_blocked_or_unassigned"
    profile=policy.get("privilege_profile","none")
    if profile=="full": return True,"allowed"
    if profile=="limited" and capability in {"service_restart","package_manage"}: return True,"limited_privilege_capability"
    return False,"device_privilege_profile_does_not_grant_capability"
def execution_decision(policy:dict[str,Any]|None)->tuple[bool,str]:
    if not policy or policy.get("access_level","blocked")=="blocked": return False,"device_access_blocked_or_unassigned"
    if policy.get("device_role")!="execution" or policy.get("execution_enabled") is not True: return False,"device_not_assigned_as_execution_node"
    if policy.get("access_level")=="restricted" and policy.get("restricted_executor_ready") is not True:
        return False,"restricted_worker_isolation_not_provisioned"
    return True,"allowed"
