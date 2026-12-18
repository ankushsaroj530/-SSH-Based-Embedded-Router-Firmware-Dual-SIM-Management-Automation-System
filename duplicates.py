import hashlib
import re
import socket
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import paramiko

MAC_RE = re.compile(r"([0-9a-f]{2}[-:]){5}[0-9a-f]{2}", re.I)
_state = {"flush_failed": False}


def _flush_arp(host):
    try:
        result = subprocess.run(["arp", "-d", host], capture_output=True,
                                text=True, check=False)
        if result.returncode != 0 and "not found" not in (
                result.stdout + result.stderr).lower():
            _state["flush_failed"] = True
    except Exception:
        _state["flush_failed"] = True


def _arp_mac(host):
    try:
        result = subprocess.run(["arp", "-a", host], capture_output=True,
                                text=True, check=False)
        match = MAC_RE.search(result.stdout)
        return match.group(0).lower().replace("-", ":") if match else None
    except Exception:
        return None


def _fingerprint(host, port, timeout=4):
    sock = None
    transport = None
    try:
        sock = socket.create_connection((host, int(port)), timeout=timeout)
        transport = paramiko.Transport(sock)
        transport.start_client(timeout=timeout)
        key = transport.get_remote_server_key()
        return hashlib.sha256(key.asbytes()).hexdigest()[:16]
    except Exception:
        return None
    finally:
        try:
            if transport is not None:
                transport.close()
            elif sock is not None:
                sock.close()
        except Exception:
            pass


def _probe_host(host, port, probes):
    fingerprints, macs = [], []
    for _ in range(probes):
        _flush_arp(host)
        fingerprint = _fingerprint(host, port)
        mac = _arp_mac(host)
        if fingerprint:
            fingerprints.append(fingerprint)
        if mac:
            macs.append(mac)
        time.sleep(0.4)
    return {"fingerprints": set(fingerprints), "macs": set(macs),
            "answered": bool(fingerprints)}


def filter_specs(specs, probes=6, max_routers=6):
    """specs: list of (host, port, user).

    * The same IP typed N times means N routers share that IP. They are
      kept as Router 1..N (see modules/same_ip.py).
    * An IP typed once that is answered by several different devices is
      expanded to that many routers automatically.
    * Two DIFFERENT addresses that reach the same router (same SSH host
      key) are tested once.
    """
    typed = Counter((s[0], s[1]) for s in specs)
    unique, seen = [], set()
    for spec in specs:
        key = (spec[0], spec[1])
        if key not in seen:
            seen.add(key)
            unique.append(spec)

    print("\nChecking addresses "
          f"({probes} probes each)...")
    with ThreadPoolExecutor(max_workers=max(1, len(unique))) as pool:
        results = list(pool.map(
            lambda s: _probe_host(s[0], s[1], probes), unique))

    count, by_fingerprint, dropped = {}, {}, set()
    for spec, info in zip(unique, results):
        host, port = spec[0], spec[1]
        key = (host, port)
        n_typed = typed[key]

        if not info["answered"]:
            print(f"  [UNREACHABLE] {host:<18}no SSH answer "
                  "(kept, the connection step will report it)")
            count[key] = n_typed
            continue

        devices = max(len(info["fingerprints"]), len(info["macs"]), 1)

        if n_typed == 1 and devices > 1:
            n = min(devices, max_routers)
            print(f"  [SAME IP]     {host:<18}{devices} different devices "
                  f"answer this IP -> testing them as Router 1..{n}")
            count[key] = n
            continue

        if n_typed > 1:
            print(f"  [SAME IP]     {host:<18}listed {n_typed} times -> "
                  f"{n_typed} routers share this IP "
                  "(Router 1.." + str(n_typed) + ")")
            if devices < n_typed:
                print(f"                only {devices} device(s) answered "
                      "in the quick probe; the connection step will look "
                      "for the rest.")
            count[key] = n_typed
            continue

        fingerprint = next(iter(info["fingerprints"]))
        if fingerprint in by_fingerprint:
            first = by_fingerprint[fingerprint]
            print(f"  [SAME DEVICE] {host:<18}is the same router as "
                  f"{first} (same SSH host key). Tested once.")
            dropped.add(key)
            continue

        by_fingerprint[fingerprint] = host
        mac = next(iter(info["macs"]), "unknown")
        print(f"  [OK]          {host:<18}one device, MAC {mac}")
        count[key] = 1

    kept, emitted = [], set()
    for spec in specs:
        key = (spec[0], spec[1])
        if key in dropped or key in emitted:
            continue
        emitted.add(key)
        kept.extend([spec] * count.get(key, 1))

    if len(kept) > max_routers:
        print(f"[WARN] {len(kept)} routers requested, using the first "
              f"{max_routers}.")
        kept = kept[:max_routers]

    if _state["flush_failed"]:
        print("\n[NOTE] The ARP cache could not be cleared, so two routers "
              "on one IP can be missed.\n       Run this program from an "
              "Administrator cmd, or type the IP once per router "
              "(e.g. 192.168.2.1, 192.168.2.1).")
    return kept