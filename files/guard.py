#!/usr/bin/python3 -I
import fcntl
import ipaddress
import json
import os
import re
import subprocess
import sys
import time

import yaml

CONFIG = "/etc/network-guard.json"
LOCK = "/run/network-guard.lock"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*args):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE,
                          timeout=60 if args == ("netplan", "apply") else 8).stdout


def discover():
    profiles = yaml.safe_load(run("netplan", "get"))["network"]["ethernets"]
    result = {}
    for name, profile in profiles.items():
        address, = profile["addresses"]
        route, = profile["routes"]
        result[name] = dict(address=address, gateway=route["via"], metric=route.get("metric", 0))
    return result


def verify(cfg):
    interfaces = cfg["interfaces"]
    require(isinstance(interfaces, dict) and interfaces, "Specify static interfaces")
    require(type(cfg["grace"]) is int and 1 <= cfg["grace"] <= 60 and
            type(cfg["cooldown"]) is int and cfg["cooldown"] >= 60, "Invalid timing")
    network = yaml.safe_load(run("netplan", "get"))["network"]
    require(network.keys() <= {"version", "renderer", "ethernets"} and
            network["version"] == 2 and network.get("renderer", "networkd") == "networkd"
            and network["ethernets"].keys() == interfaces.keys(), "Unsupported Netplan topology")
    run("systemctl", "is-active", "--quiet", "systemd-networkd.service")
    rules = json.loads(run("ip", "-j", "-4", "rule", "show"))
    require(rules == [{"priority": priority, "src": "all", "table": table}
                      for priority, table in [(0, "local"), (32766, "main"), (32767, "default")]],
            "Custom IPv4 routing rules are unsupported")
    addresses = set()
    metrics = set()
    for name, spec in interfaces.items():
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,14}", name) and name != "lo"
                and spec.keys() == {"address", "gateway", "metric"}, "Invalid interface spec")
        addr = ipaddress.IPv4Interface(spec["address"])
        gw = ipaddress.IPv4Address(spec["gateway"])
        metric = spec["metric"]
        require(str(addr) == spec["address"] and str(gw) == spec["gateway"]
                and gw in addr.network and gw != addr.ip and addr.ip not in addresses
                and all(ip not in (addr.network.network_address, addr.network.broadcast_address)
                        and not (ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_link_local)
                        for ip in (gw, addr.ip))
                and type(metric) is int and 0 <= metric < 2**32 and metric not in metrics,
                "Invalid address, gateway or duplicate metric")
        addresses.add(addr.ip)
        metrics.add(metric)
        profile = network["ethernets"][name]
        if "match" in profile or "set-name" in profile:
            match = profile.get("match", {})
            mac = match.get("macaddress", "")
            require(match.keys() == {"macaddress"} and profile.get("set-name", name) == name
                    and re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", mac),
                    f"Ambiguous match or rename on {name}")
            links = json.loads(run("ip", "-j", "link", "show"))
            owners = [link["ifname"] for link in links
                      if link.get("address", "").lower() == mac.lower()]
            require(owners == [name], f"MAC address mismatch or duplicate on {name}")
        require(profile.keys() <= {"match", "set-name", "addresses", "routes", "nameservers", "renderer",
                                   "dhcp4", "dhcp6", "optional"}
                and profile.get("renderer", "networkd") == "networkd"
                and profile.get("dhcp4", False) is False and profile.get("dhcp6", False) is False
                and profile["addresses"] == [str(addr)] and len(profile["routes"]) == 1,
                f"Unsupported static profile for {name}")
        route = profile["routes"][0]
        require(route.keys() <= {"to", "via", "metric"} and route["to"] in ("default", "0.0.0.0/0")
                and route["via"] == str(gw) and route.get("metric", 0) == metric,
                f"Default route mismatch for {name}")


def healthy(cfg):
    ok = True
    defaults = json.loads(run("ip", "-j", "-4", "route", "show", "table", "main", "default"))
    require(isinstance(defaults, list), "Invalid routes")
    seen = set()
    for route in defaults:
        name = route["dev"]
        spec = cfg["interfaces"][name]
        require(name not in seen and route["dst"] == "default" and
                route["gateway"] == spec["gateway"] and route.get("metric", 0) == spec["metric"]
                and route.get("type", "unicast") == "unicast" and "nexthops" not in route
                and not route.get("flags"), "Conflicting default route")
        seen.add(name)
    for name, spec in cfg["interfaces"].items():
        link, = json.loads(run("ip", "-j", "addr", "show", "dev", name))
        require(link["ifname"] == name and {"UP", "LOWER_UP"} <= set(link["flags"])
                and "master" not in link and isinstance(link["addr_info"], list),
                f"Unavailable interface {name}")
        local = [f"{a['local']}/{a['prefixlen']}" for a in link["addr_info"]
                 if a["family"] == "inet" and a["scope"] == "global"]
        require(local in ([], [spec["address"]]), f"Conflicting address on {name}")
        if not local or name not in seen:
            print(f"{name}: address present={bool(local)}, default present={name in seen}", flush=True)
            ok = False
    return ok


def check(cfg):
    verify(cfg)
    return healthy(cfg)


def guard(cfg, lock):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    if check(cfg):
        return
    lock.seek(0)
    last = lock.read()
    if last and time.monotonic() - float(last) < cfg["cooldown"]:
        print("Recovery deferred during cooldown")
        return
    time.sleep(cfg["grace"])
    if check(cfg):
        return
    lock.seek(0)
    lock.truncate()
    lock.write(str(time.monotonic()))
    lock.flush()
    print("Applying Netplan", flush=True)
    run("netplan", "apply")
    time.sleep(5)
    require(check(cfg), "Recovery failed")


if __name__ == "__main__":
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    if sys.argv[1:] == ["--validate"]:
        cfg = json.load(sys.stdin)
        if cfg["interfaces"] == "auto":
            cfg["interfaces"] = discover()
        require(check(cfg), "Refusing installation on unhealthy host")
        print(json.dumps(cfg))
    else:
        with open(LOCK, "a+") as lock, open(CONFIG) as config:
            guard(json.load(config), lock)
