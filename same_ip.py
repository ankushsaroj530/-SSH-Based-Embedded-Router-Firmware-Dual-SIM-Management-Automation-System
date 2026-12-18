
"""Manage routers that share the same LAN IP address.

Each router receives a temporary unique IP. The original shared IP is
removed only after the temporary IP has been verified through SSH.
All address changes are runtime-only.
"""

import contextlib
import ctypes
import os
import shlex
import socket
import subprocess
import threading
import time

from modules.ssh_manager import SSHManager


IDENT = r'''
IP="$1"
LINE="$(ip -4 -o addr show 2>/dev/null | awk -v ip="$IP" \
'{split($4,a,"/"); if (a[1]==ip) {print $2" "$4; exit}}')"
DEV="${LINE%% *}"
echo "DEV=$DEV"
echo "CIDR=${LINE#* }"
[ -n "$DEV" ] && echo "DEVMAC=$(cat /sys/class/net/$DEV/address 2>/dev/null)"
for f in /sys/class/net/*/address; do
  m="$(cat "$f" 2>/dev/null)"
  case "$m" in ""|00:00:00:00:00:00) continue;; esac
  echo "MAC=$m"
done
'''


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        try:
            return os.geteuid() == 0
        except Exception:
            return False


def tcp_open(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def flush_arp(host):
    try:
        subprocess.run(
            ["arp", "-d", host],
            capture_output=True,
            text=True,
            check=False
        )
    except Exception:
        pass


def _quiet_close(ssh):
    try:
        if ssh and ssh.client:
            ssh.client.close()
        if ssh:
            ssh.client = None
    except Exception:
        pass


def _run(ssh, command, timeout=15):
    return ssh.execute_command(command, timeout=timeout)


class AddressManager:

    def __init__(self, config, out=None):
        self.config = config
        self.out = out
        self.lock = threading.RLock()
        self.groups = {}
        self._warned = set()
        self.last_reason = ""

    # ---------------------------------------------------------
    # General helpers
    # ---------------------------------------------------------

    def register(self, group):
        key = (group[0].host, group[0].port)
        self.groups[key] = group

        for rt in group:
            rt.shared = True
            rt.addressed = False
            rt.macs = set()

    def group_of(self, rt):
        return self.groups.get((rt.host, rt.port), [rt])

    @contextlib.contextmanager
    def _bind(self, rt):
        if self.out is not None and rt is not None:
            with self.out.bind(rt.label):
                yield
        else:
            yield

    def _say(self, rt, message):
        with self._bind(rt):
            print(message)

    def _warn_once(self, rt, key, message):
        if (rt.label, key) not in self._warned:
            self._warned.add((rt.label, key))
            self._say(rt, message)

    def _identify(self, ssh, ip):
        command = (
            "sh -c " + shlex.quote(IDENT) + " ident " + shlex.quote(ip)
        )

        status, output, error = _run(ssh, command, timeout=20)

        info = {
            "dev": "",
            "cidr": "",
            "devmac": "",
            "macs": set()
        }

        for line in (output or "").splitlines():
            key, _, value = line.partition("=")
            value = value.strip()

            if key == "DEV":
                info["dev"] = value
            elif key == "CIDR":
                info["cidr"] = value if "/" in value else ""
            elif key == "DEVMAC":
                info["devmac"] = value.upper()
            elif key == "MAC" and value:
                info["macs"].add(value.upper())

        return info

    @staticmethod
    def _identity(info):
        """Use the LAN interface MAC as the primary router identity."""
        if info.get("devmac"):
            return {info["devmac"].upper()}

        return {
            mac.upper()
            for mac in info.get("macs", set())
            if mac
        }

    def _alias_ip(self, rt, primary):
        parts = primary.split(".")

        if len(parts) != 4 or not all(p.isdigit() for p in parts):
            return None

        start = int(self.config.get("same_ip_alias_start", 10))
        last = start + rt.index

        if last > 254:
            return None

        return ".".join(parts[:3] + [str(last)])

    def _verify(self, alias, rt, identity_macs):
        """Connect to the temporary IP and verify its LAN MAC."""
        flush_arp(alias)

        for _ in range(8):
            if tcp_open(alias, rt.port, 2.0):
                break
            time.sleep(1)
        else:
            return None

        session = SSHManager()

        if not session.connect(
            alias,
            rt.username,
            rt.password,
            rt.port,
            quiet=True
        ):
            return None

        info = self._identify(session, alias)
        found_identity = self._identity(info)

        if not (found_identity & identity_macs):
            _quiet_close(session)
            return None

        return session

    @staticmethod
    def _address_present(output, ip):
        """Check an exact IPv4 address, not a substring."""
        for line in (output or "").splitlines():
            fields = line.split()

            if len(fields) >= 4:
                address = fields[3].split("/")[0]
                if address == ip:
                    return True

        return False

    # ---------------------------------------------------------
    # Assign a unique IP to one router
    # ---------------------------------------------------------

    def _assign(self, rt, session, info):
        dev = info["dev"]
        cidr = info["cidr"]

        if not dev or not cidr or "/" not in cidr:
            self._say(rt, "[FAIL] Could not identify the router LAN interface.")
            return None

        primary, prefix = cidr.split("/", 1)
        alias = self._alias_ip(rt, primary)

        if not alias:
            self._say(rt, f"[FAIL] Cannot create a temporary IP from {primary}.")
            return None

        alias_cidr = f"{alias}/{prefix}"
        identity = self._identity(info)

        if not identity:
            self._say(rt, "[FAIL] Could not identify the router LAN MAC.")
            return None

        # Add temporary IP.
        command = (
            f"ip addr add {shlex.quote(alias_cidr)} "
            f"dev {shlex.quote(dev)}"
        )

        status, output, error = _run(session, command)

        if status != 0 and "file exists" not in (
            (output or "") + (error or "")
        ).lower():
            self._say(
                rt,
                "[FAIL] Could not add temporary IP: "
                + ((error or output or "").strip())
            )
            return None

        # Confirm SSH on the temporary IP.
        check = self._verify(alias, rt, identity)

        if check is None:
            self._say(rt, f"[FAIL] Temporary IP {alias} did not pass SSH verification.")
            _run(
                session,
                f"ip addr del {shlex.quote(alias_cidr)} "
                f"dev {shlex.quote(dev)} 2>/dev/null"
            )
            return None

        # Remove original IP through the new SSH connection.
        # Check the result instead of silently ignoring errors.
        try:
            command = (
                "echo 1 > /proc/sys/net/ipv4/conf/"
                + shlex.quote(dev)
                + "/promote_secondaries; "
                "echo 1 > /proc/sys/net/ipv4/conf/all/promote_secondaries; "
                "ip addr del "
                + shlex.quote(cidr)
                + " dev "
                + shlex.quote(dev)
            )

            status, output, error = _run(check, command, timeout=20)

            # Check actual interface addresses several times.
            removed = False

            for attempt in range(5):
                status2, address_output, address_error = _run(
                    check,
                    "ip -4 -o addr show dev " + shlex.quote(dev),
                    timeout=10
                )

                original_present = self._address_present(
                    address_output, primary
                )
                alias_present = self._address_present(
                    address_output, alias
                )

                if alias_present and not original_present:
                    removed = True
                    break

                if original_present:
                    # Retry deletion if the original address remains.
                    _run(
                        check,
                        "ip addr del "
                        + shlex.quote(cidr)
                        + " dev "
                        + shlex.quote(dev),
                        timeout=10
                    )

                time.sleep(1)

            if not removed:
                self._say(
                    rt,
                    f"[FAIL] {primary} is STILL active on {dev}. "
                    f"Temporary IP {alias} exists, but the original IP "
                    "could not be removed. This router has NOT been "
                    "marked as assigned."
                )
                return None

        finally:
            _quiet_close(check)

        rt.dev = dev
        rt.primary_cidr = cidr
        rt.alias = alias_cidr

        return alias

    # ---------------------------------------------------------
    # Match the router that currently answers on the shared IP
    # ---------------------------------------------------------

    def _match(self, group, identity):
        if not identity:
            return None

        for rt in group:
            if rt.addressed and rt.mac and rt.mac.upper() in identity:
                self._warn_once(
                    rt,
                    "still",
                    "[WARN] An already assigned router is answering "
                    "on the shared IP."
                )
                return None

        pending = [rt for rt in group if not rt.addressed]

        for rt in pending:
            if rt.mac and rt.mac.upper() in identity:
                return rt

        fresh = [rt for rt in pending if not rt.mac]

        if fresh:
            return fresh[0]

        if pending:
            self._say(
                pending[0],
                "[WARN] Unknown LAN MAC. Matching by router order."
            )
            return pending[0]

        return None

    def _claim_any(self, group):
        pending = [rt for rt in group if not rt.addressed]

        if not pending:
            return None

        host = group[0].host
        port = group[0].port

        flush_arp(host)

        if not tcp_open(host, port, 2.0):
            self.last_reason = f"Nothing answers on {host}:{port}."
            return None

        probe = pending[0]
        session = SSHManager()

        if not session.connect(
            host,
            probe.username,
            probe.password,
            port,
            quiet=True
        ):
            self.last_reason = "SSH login failed."
            return None

        target = None
        info = None
        alias = None

        try:
            info = self._identify(session, host)
            identity = self._identity(info)

            if not info["dev"] or not info["cidr"] or not identity:
                self.last_reason = "Could not identify LAN interface or MAC."
                return None

            target = self._match(group, identity)

            if target is None:
                self.last_reason = (
                    "The device answering on the shared IP is already assigned."
                )
                return None

            alias = self._assign(target, session, info)

            if alias is None:
                self.last_reason = "Temporary address assignment failed."
                return None

        finally:
            _quiet_close(session)

        identity = self._identity(info)

        # Store only the LAN MAC as the stable identity.
        target.macs = identity
        target.mac = info["devmac"] or sorted(identity)[0]

        with self._bind(target):
            attached = target.attach(alias)

        if not attached:
            target.addressed = False
            self.last_reason = f"Could not attach SSH session to {alias}."
            return None

        target.addressed = True

        self._say(
            target,
            f"[PASS] Own address {alias}; original shared IP released. "
            f"LAN MAC: {target.mac}"
        )

        return target

    # ---------------------------------------------------------
    # Public connection methods
    # ---------------------------------------------------------

    def connect_group(self, group):
        host, port = group[0].host, group[0].port
        timeout = int(self.config.get("same_ip_claim_timeout", 120))

        print(
            f"{len(group)} routers share {host}:{port}. "
            "Giving each router its own temporary address..."
        )

        if not is_admin():
            print(
                "[NOTE] Run CMD as Administrator so the Windows ARP "
                "cache can be cleared."
            )

        started = time.time()
        deadline = started + timeout
        last_note = 0

        while time.time() < deadline:
            if all(rt.addressed for rt in group):
                break

            with self.lock:
                claimed = self._claim_any(group)

            if claimed is None:
                time.sleep(2)
                waited = time.time() - started

                if waited - last_note >= 15:
                    last_note = waited
                    done = sum(rt.addressed for rt in group)

                    print(
                        f"[INFO] {done} of {len(group)} found, "
                        f"still looking ({int(waited)}s): "
                        f"{self.last_reason}"
                    )

        done = sum(rt.addressed for rt in group)

        for rt in group:
            if not rt.addressed:
                rt.connected = False
                rt.error = "not found or could not be separated from shared IP"

                self._say(
                    rt,
                    f"[FAIL] Router not connected. Only {done} of "
                    f"{len(group)} routers were assigned unique IPs."
                )

    def reclaim(self, rt, timeout):
        group = self.group_of(rt)
        deadline = time.time() + timeout
        started = time.time()
        last_note = 0

        while time.time() < deadline:
            if rt.addressed:
                return True

            with self.lock:
                if rt.addressed:
                    return True
                self._claim_any(group)

            if rt.addressed:
                return True

            waited = time.time() - started

            if waited - last_note >= 30:
                last_note = waited
                self._say(rt, f"[INFO] Still waiting... {int(waited)}s")

            time.sleep(2)

        return rt.addressed

    def restore(self, rt):
        """Best-effort restoration of the original shared IP."""
        if not (
            rt.shared
            and rt.addressed
            and rt.dev
            and rt.primary_cidr
            and rt.alias
            and rt.connected
        ):
            return

        try:
            rt.ssh.execute_command(
                f"ip addr add {shlex.quote(rt.primary_cidr)} "
                f"dev {shlex.quote(rt.dev)} 2>/dev/null; "
                f"ip addr del {shlex.quote(rt.alias)} "
                f"dev {shlex.quote(rt.dev)} 2>/dev/null",
                timeout=10
            )
        except Exception:
            pass
