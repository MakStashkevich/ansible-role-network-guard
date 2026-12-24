"""Run real Ansible file operations under a temporary prefix. No system commands."""
import sys
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import yaml
from test_guard import CFG, LINK, NET, ROUTES

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    role = root / "ansible-role-network-guard"
    for folder in ("tasks", "files", "defaults"):
        shutil.copytree(folder, role / folder)
    for folder in ("etc/systemd/system", "etc/needrestart/conf.d", "usr/local/sbin"):
        (root / folder).mkdir(parents=True)
    guard = role / "files/guard.py"
    mock = Path("tests/test_guard.py").read_text().split("def fake")[1].split("class Tests")[0]
    guard.write_text(guard.read_text().replace('if __name__', f'''
NET, LINK, ROUTES = {NET!r}, {LINK!r}, {ROUTES!r}
def run{mock}
if __name__'''))
    tasks = role / "tasks/main.yml"
    data = yaml.safe_load(tasks.read_text())
    for task in data:
        for step in task.get("block", [task]):
            if "ansible.builtin.systemd_service" in step:
                step.pop("ansible.builtin.systemd_service")
                step["ansible.builtin.debug"] = {"msg": "mock systemd"}
            command = step.get("ansible.builtin.command")
            if isinstance(command, dict):
                command["argv"][0] = sys.executable
            if isinstance(command, str):
                step["ansible.builtin.command"] = "/bin/echo inactive"
            for module in ("copy", "stat", "file"):
                params = step.get("ansible.builtin." + module)
                if params:
                    key = "dest" if module == "copy" else "path"
                    params[key] = str(root) + "/" + params[key].lstrip("/")
    tasks.write_text(yaml.safe_dump(data))
    shutil.copy("tests/play.yml", root)
    for index, (enabled, defer, repeat) in enumerate([(True, True, False), (True, True, True), (True, True, True),
                                    (True, False, False), (False, False, False), (False, False, True)]):
        variables = dict(network_guard_interfaces="auto" if index == 0 else CFG["interfaces"], network_guard_enabled=enabled,
                         network_guard_defer_networkd=defer)
        if index == 2:
            variables.update(network_guard_interfaces={}, network_guard_skip_unsupported=True,
                             network_guard_defer_networkd=False)
        result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local",
                                 "play.yml", "-e", json.dumps(variables)], cwd=root,
                                env=dict(os.environ, ANSIBLE_ROLES_PATH=str(root), ANSIBLE_NOCOLOR="1"),
                                stdout=subprocess.PIPE, text=True)
        print(result.stdout if result.returncode else result.stdout.strip().splitlines()[-1])
        result.check_returncode()
        if index == 2:
            assert "Skipping network guard" in result.stdout
        if enabled:
            assert json.loads((root / "etc/network-guard.json").read_text()) == CFG
        assert ("changed=0" in result.stdout.split("PLAY RECAP")[-1]) == repeat
        assert (root / "etc/network-guard.json").exists() == enabled
        assert bool(list((root / "etc/needrestart/conf.d").glob("*"))) == defer
