from __future__ import annotations
import pytest
from control_plane.device_access import (access_decision, capability_decision, execution_decision,
    parse_tailscale_status, validate_device_policy)
from control_plane.storage import SQLiteStore


def test_tailscale_inventory_normalizes_devices_without_exposing_node_keys():
    data={"Self":{"PublicKey":"nodekey-self","HostName":"oracle","DNSName":"oracle.tailnet.ts.net.","OS":"linux","TailscaleIPs":["100.64.0.1"],"Online":True},
          "Peer":{"nodekey-pi":{"PublicKey":"nodekey-pi","HostName":"pi5","OS":"linux","TailscaleIPs":["100.64.0.2"],"Online":True},
                  "nodekey-laptop":{"PublicKey":"nodekey-laptop","HostName":"laptop","OS":"windows","TailscaleIPs":["100.64.0.3"],"Online":False}}}
    devices=parse_tailscale_status(data)
    assert len(devices)==3
    assert devices[0]["is_self"] is True and devices[0]["hostname"]=="oracle"
    assert devices[1]["device_id"].startswith("ts_") and devices[1]["tailscale_ips"]==["100.64.0.2"]
    assert all("PublicKey" not in d and "nodekey" not in str(d) for d in devices)


def test_tailnet_parser_rejects_invalid_status():
    with pytest.raises(ValueError): parse_tailscale_status({"Peer":{}})
    with pytest.raises(ValueError): parse_tailscale_status({"Self":{},"Peer":[]})


def test_control_plane_is_permanently_blocked():
    with pytest.raises(ValueError):
        validate_device_policy({"access_level":"full","device_role":"control_plane","execution_enabled":False,"privilege_profile":"full"},is_control_plane=True)
    assert validate_device_policy({"access_level":"blocked","device_role":"control_plane","execution_enabled":False,"privilege_profile":"none"},is_control_plane=True)["access_level"]=="blocked"


def test_policy_separates_access_privilege_and_execution():
    restricted={"access_level":"restricted","device_role":"restricted_device","execution_enabled":False,"privilege_profile":"limited"}
    assert access_decision(restricted)==(True,"allowed")
    assert access_decision(restricted,privileged=True)[0] is False
    assert capability_decision(restricted,"service_restart")[0] is True
    assert capability_decision(restricted,"arbitrary_shell")[0] is False
    assert execution_decision(restricted)[0] is False
    full={"access_level":"full","device_role":"execution","execution_enabled":True,"privilege_profile":"full"}
    assert access_decision(full,privileged=True)[0] is True
    assert execution_decision(full)==(True,"allowed")
    assert execution_decision(None)[0] is False


def test_new_nodes_default_blocked_but_pi5_owner_seed_is_full(tmp_path):
    store=SQLiteStore(str(tmp_path/"policy.sqlite3"))
    store.register_node({"node_id":"new-laptop","hostname":"new-laptop","tailscale_ip":"100.64.0.9"})
    assert store.get_node_access_policy("new-laptop")["access_level"]=="blocked"
    pi=store.get_node_access_policy("pi5")
    assert pi["access_level"]=="full" and pi["execution_enabled"] is True
    oracle=store.get_device_policy("node:oracle")
    assert oracle["access_level"]=="blocked" and oracle["device_role"]=="control_plane"


def test_tailnet_inventory_preserves_policy_and_cannot_unlock_self(tmp_path):
    store=SQLiteStore(str(tmp_path/"policy.sqlite3"))
    store.upsert_device_inventory({"device_id":"ts_self","hostname":"oracle","tailscale_ips":["100.64.0.1"],"online":True,"is_self":True})
    self_policy=store.get_device_policy("ts_self")
    assert self_policy["access_level"]=="blocked" and self_policy["privilege_profile"]=="none"
    with pytest.raises(ValueError):
        store.set_device_policy("ts_self",{"access_level":"full","device_role":"execution","execution_enabled":True,"privilege_profile":"full"},"owner")
    store.upsert_device_inventory({"device_id":"ts_new","hostname":"new-laptop","tailscale_ips":["100.64.0.9"],"online":False,"is_self":False})
    assert store.get_device_policy("ts_new")["access_level"]=="blocked"
