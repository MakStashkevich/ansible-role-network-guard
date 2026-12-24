# ansible-role-network-guard

English · [Русский](README.ru.md)

an Ansible role that installs a small script and a systemd timer on your VPS. if the static IPv4 address or the default route disappears, the server can reapply its own Netplan configuration

## why

i wrote this for my Minecraft server after my hosting provider changed its IP and i couldn’t get back in. at all

and the funny thing is, even if i know exactly which command i want to run on the server, i still need to get into the server to run it

say the new IP is already in Netplan and everything works. then one day i’m updating packages, `systemd-networkd` restarts and the default route disappears. my first thought is to SSH in and run `sudo netplan apply`

great. how do i SSH in?

so i figured i’d put that check on the server while i still had access. it already knows which address and route it’s supposed to have. it can check whether they’re there and try to bring them back on its own

**if the provider changes my IP again, the script has no way of knowing the new one.** i still need to get it from the provider, update the network configuration through their console if needed, then rerun the role once the connection works

the first version had one interface name hardcoded for one VPS. then i wanted the same thing on my other servers, so i pulled it out of the Minecraft playbook

there’s one distinction i care about here. if the route is **missing**, i want the server to try putting it back. if there’s a **different** route, i’d like to know who put it there before my script decides to change anything

## what happens on the server

Ansible checks the live network against Netplan while SSH still works. it saves the expected addresses, gateways and metrics in `/etc/network-guard.json`. the script runs locally from then on. it doesn’t need the Ansible controller, DNS or a public IP to ping

1. the timer first runs 90 seconds after boot, or immediately if you enable it later. the next check runs a minute after the previous one finishes.
2. if an address or default route is missing, the script waits 10 seconds and checks again. sometimes the network is just being reconfigured.
3. if it’s still missing and the configuration still matches, the script runs `netplan apply` and checks again five seconds later.

a conflicting address or route, a down link, an unsupported profile or a failed inspection stops recovery. `flock` prevents overlapping runs. attempts are at least five minutes apart, even if the last one failed. the timestamp lives in `/run/network-guard.lock` until reboot. systemd limits each run to 240 seconds

**make sure you can open your provider’s console first.** `netplan apply` applies the whole machine’s configuration and can disconnect SSH. there’s no automatic rollback. disable any competing recovery script and check for existing files named `network-guard` before installing

## will it work on my VPS?

i’d start with these three commands

```sh
sudo netplan get
ip -4 addr
ip -4 route show table main default
```

- each Ethernet profile needs one static IPv4 address and one default route in `routes`, with a gateway in the same subnet. use distinct metrics across interfaces. an omitted metric counts as zero.
- the profile name, interface name and optional `set-name` must match. an exact `match.macaddress` is fine if it belongs to exactly one interface.
- the role expects the standard IPv4 rules for `local`, `main` and `default`. DHCP, /31 and /32, `gateway4`, `on-link`, explicit IPv6 addresses, extra routes, bridges, VLANs and policy routing are outside its scope. avoid using it alongside another network manager or custom networkd overrides. the script can’t detect every external change.

you’ll need ansible-core 2.16+ on the controller (tested with 2.21.6). the VPS needs root access via `become`, systemd, active `systemd-networkd`, Netplan with `netplan get`, iproute2 with JSON output and PyYAML available to `/usr/bin/python3`. the role doesn’t install packages

## installation

from the root of your Ansible project

```sh
git submodule add https://github.com/MakStashkevich/ansible-role-network-guard.git roles/ansible-role-network-guard
git add .gitmodules roles/ansible-role-network-guard
```

commit the submodule and `.gitmodules`. after cloning the project, run `git submodule update --init --recursive`

put `guard.yml` next to the `roles/` directory and add your servers to the `vps` group in `inventory.yml`

```yaml
- hosts: vps
  become: true
  gather_facts: false
  serial: 1
  roles:
    - ansible-role-network-guard
```

```sh
ansible-playbook -i inventory.yml guard.yml --check
ansible-playbook -i inventory.yml guard.yml
```

the first command reads the live network even in check mode. review the result before running the second one. installation requires a healthy network. i’d try one host first with `--limit`

## settings

| variable | default | what it does |
|---|---|---|
| `network_guard_enabled` | `true` | install the guard. set to `false` to remove it |
| `network_guard_interfaces` | `auto` | read all Ethernet profiles from Netplan at install time |
| `network_guard_grace_seconds` | `10` | wait before checking again (1–60 seconds) |
| `network_guard_cooldown_seconds` | `300` | minimum time between recovery attempts (at least 60 seconds) |
| `network_guard_defer_networkd` | `false` | ask needrestart to leave systemd-networkd running during upgrades |
| `network_guard_skip_unsupported` | `false` | set to `true` to skip installation if the network check fails. existing files and timer stay as they are |

if you want to specify the addresses yourself, list **every** Ethernet profile. these values have to match what’s already on the server. the role never edits Netplan YAML

```yaml
- hosts: vps
  become: true
  gather_facts: false
  serial: 1
  roles:
    - role: ansible-role-network-guard
      network_guard_interfaces:
        ens3:
          address: 192.0.2.2/24
          gateway: 192.0.2.1
          metric: 100
      network_guard_grace_seconds: 10
      network_guard_cooldown_seconds: 300
      network_guard_defer_networkd: false
```

for a second interface add, for example, `ens4: {address: 198.51.100.2/24, gateway: 198.51.100.1, metric: 200}` alongside `ens3`

if you enable `network_guard_defer_networkd`, you’ll need `/usr/sbin/needrestart`, `/etc/needrestart/conf.d` and Perl. the role validates the override with Perl. other tools can still restart networkd. schedule a manual restart during maintenance after upgrades. setting this back to `false` removes the override

## logs and removal

```sh
systemctl list-timers network-guard.timer
journalctl -u network-guard.service -n 50
```

to stop future checks, run `sudo systemctl disable --now network-guard.timer`. a check already in progress can still finish

to remove the timer, service, script, saved configuration and needrestart override, run

```sh
ansible-playbook -i inventory.yml guard.yml -e '{"network_guard_enabled":false}'
```

the role waits for an active check to finish. if you’re changing the network, remove the guard first and reinstall it once the new configuration works. if several projects deploy to the same VPS, keep their settings in sync or the next deploy may turn it back on

## tests

you’ll need Make, Perl and Python 3.11+

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ansible-core PyYAML
make check
```

`make check` runs a syntax check, unit tests and six Ansible runs in a temporary directory. it checks file changes, Perl syntax, repeated installation and removal. network commands and systemd are mocked. actual recovery on a live VPS is a separate test
