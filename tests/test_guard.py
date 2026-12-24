import json
import tempfile
import unittest
from unittest.mock import patch

from files import guard

CFG = dict(grace=10, cooldown=300, interfaces={
    "ens3": dict(address="192.0.2.2/24", gateway="192.0.2.1", metric=100)})
PROFILE = dict(addresses=["192.0.2.2/24"], routes=[
    dict(to="default", via="192.0.2.1", metric=100)])
NET = dict(network=dict(version=2, ethernets=dict(ens3=PROFILE)))
LINK = [dict(ifname="ens3", flags=["UP", "LOWER_UP"], addr_info=[
    dict(local="192.0.2.2", prefixlen=24, family="inet", scope="global")])]
ROUTES = [dict(dev="ens3", dst="default", gateway="192.0.2.1", metric=100)]


def fake(*args):
    if args == ("netplan", "get"):
        return json.dumps(NET)
    if "rule" in args:
        return json.dumps([dict(priority=0, src="all", table="local"),
                           dict(priority=32766, src="all", table="main"),
                           dict(priority=32767, src="all", table="default")])
    if args[0] == "systemctl":
        return ""
    if args[0] == "ip":
        return json.dumps(LINK if "addr" in args else ROUTES)
    raise AssertionError(args)


class Tests(unittest.TestCase):
    def setUp(self):
        self.lock = tempfile.NamedTemporaryFile(mode="w+")
        self.addCleanup(self.lock.close)
        self.calls = 0
        self.route = ROUTES
        self.link = LINK
        self.restore = True
        self.enterContext(patch.object(guard, "run", self.run_command))
        self.sleep = self.enterContext(patch.object(guard.time, "sleep"))

    def run_command(self, *args):
        if args == ("netplan", "apply"):
            self.calls += 1
            if self.restore:
                self.link, self.route = LINK, ROUTES
            return ""
        if args[0] == "ip" and "rule" not in args:
            return json.dumps(self.link if "addr" in args else self.route)
        return fake(*args)

    def test_normal(self):
        guard.guard(CFG, self.lock)
        self.sleep.assert_not_called()
        self.assertEqual(self.calls, 0)

    def test_missing_address(self):
        self.link = [dict(LINK[0], addr_info=[])]
        guard.guard(CFG, self.lock)
        self.assertEqual(self.calls, 1)

    def test_missing_route_and_cooldown(self):
        self.route = []
        guard.guard(CFG, self.lock)
        self.route = []
        guard.guard(CFG, self.lock)
        self.assertEqual(self.calls, 1)

    def test_failed_recovery(self):
        self.route = []
        self.restore = False
        with self.assertRaisesRegex(ValueError, "Recovery failed"):
            guard.guard(CFG, self.lock)
        guard.guard(CFG, self.lock)
        self.assertEqual(self.calls, 1)

    def test_transient(self):
        self.route = []
        self.sleep.side_effect = lambda _: setattr(self, "route", ROUTES)
        guard.guard(CFG, self.lock)
        self.sleep.assert_called_once_with(10)
        self.assertEqual(self.calls, 0)

    def test_conflicts(self):
        for self.route in (ROUTES * 2, [dict(ROUTES[0], metric=1)]):
            with self.assertRaises(ValueError):
                guard.guard(CFG, self.lock)
        self.route = []
        for field in (dict(dhcp4=True), dict(renderer="NetworkManager"), dict(match={})):
            with patch.dict(PROFILE, field), self.assertRaises(ValueError):
                guard.guard(CFG, self.lock)
        self.assertEqual(self.calls, 0)

    def test_lock(self):
        guard.fcntl.flock(self.lock, guard.fcntl.LOCK_EX)
        self.route = []
        with open(self.lock.name, "a+") as other:
            guard.guard(CFG, other)
        self.sleep.assert_not_called()
        self.assertEqual(self.calls, 0)

    def test_apply_error_is_throttled(self):
        self.route = []
        original = self.run_command

        def failing(*args):
            if args == ("netplan", "apply"):
                self.calls += 1
                raise OSError("apply failed")
            return original(*args)

        with patch.object(guard, "run", failing):
            with self.assertRaises(OSError):
                guard.guard(CFG, self.lock)
            guard.guard(CFG, self.lock)
        self.assertEqual(self.calls, 1)

    def test_two_interfaces(self):
        spec = dict(address="198.51.100.2/24", gateway="198.51.100.1", metric=200)
        profile = dict(addresses=[spec["address"]], routes=[
            dict(to="default", via=spec["gateway"], metric=200)])
        cfg = dict(CFG, interfaces=dict(CFG["interfaces"], ens4=spec))
        self.route = ROUTES + [dict(dev="ens4", dst="default", gateway=spec["gateway"], metric=200)]

        def multi(*args):
            if args[-1] == "ens4":
                return json.dumps([dict(LINK[0], ifname="ens4", addr_info=[
                    dict(LINK[0]["addr_info"][0], local="198.51.100.2")])])
            return self.run_command(*args)

        with patch.dict(NET["network"]["ethernets"], ens4=profile), patch.object(guard, "run", multi):
            self.assertTrue(guard.check(cfg))
            with self.assertRaises(ValueError):
                guard.check(CFG)
            self.route = ROUTES
            self.assertFalse(guard.check(cfg))

    def test_auto_discovery(self):
        self.assertEqual(guard.discover(), CFG["interfaces"])
        with patch.dict(PROFILE, addresses=PROFILE["addresses"] * 2):
            with self.assertRaises(ValueError):
                guard.discover()

    def test_changed_profile_during_grace(self):
        self.route = []
        with patch.dict(PROFILE):
            self.sleep.side_effect = lambda _: PROFILE.update(dhcp4=True)
            with self.assertRaises(ValueError):
                guard.guard(CFG, self.lock)
        self.assertEqual(self.calls, 0)

    def test_static_mac_profile(self):
        mac = "02:00:00:00:00:0a"
        links = [dict(ifname="ens3", address=mac)]
        profile = dict(match=dict(macaddress=mac.upper()), **{"set-name": "ens3"},
                       routes=[dict(to="default", via="192.0.2.1")],
                       nameservers=dict(addresses=["192.0.2.3"], search=["example.org"]))

        def matched(*args):
            if args == ("ip", "-j", "link", "show"):
                return json.dumps(links)
            return self.run_command(*args)

        self.route = [dict(dev="ens3", dst="default", gateway="192.0.2.1", flags=[])]
        with patch.dict(PROFILE, profile), patch.object(guard, "run", matched):
            cfg = dict(CFG, interfaces=guard.discover())
            self.assertTrue(guard.check(cfg))
            self.route = []
            for invalid in [{"set-name": "ens4"}, {"match": {"name": "ens*"}},
                            {"match": {"macaddress": "02:00:00:00:00:0b"}}]:
                with patch.dict(PROFILE, invalid), self.assertRaises(ValueError):
                    guard.guard(cfg, self.lock)
            links.append(dict(ifname="ens4", address=mac))
            with self.assertRaises(ValueError):
                guard.guard(cfg, self.lock)
        self.assertEqual(self.calls, 0)

    def test_policy_routing_blocks_recovery(self):
        def custom_rules(*args):
            if "rule" in args:
                return json.dumps([dict(priority=42, src="all", table="vpn")])
            return self.run_command(*args)

        self.route = []
        with patch.object(guard, "run", custom_rules), self.assertRaisesRegex(ValueError, "routing rules"):
            guard.guard(CFG, self.lock)
        self.assertEqual(self.calls, 0)

    def test_static_profile_without_match_or_metric(self):
        profile = dict(routes=[dict(to="default", via="192.0.2.1")],
                       nameservers=dict(addresses=["192.0.2.3", "192.0.2.4", "192.0.2.5"]))
        self.route = [dict(dst="default", gateway="192.0.2.1", dev="ens3",
                           protocol="static", flags=[])]
        with patch.dict(PROFILE, profile):
            cfg = dict(CFG, interfaces=guard.discover())
            self.assertEqual(cfg["interfaces"]["ens3"]["metric"], 0)
            self.assertTrue(guard.check(cfg))
            self.route[0]["metric"] = 100
            with self.assertRaisesRegex(ValueError, "Conflicting default route"):
                guard.guard(cfg, self.lock)
        self.assertEqual(self.calls, 0)
