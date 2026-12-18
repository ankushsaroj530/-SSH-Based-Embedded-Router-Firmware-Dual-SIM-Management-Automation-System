import os
import re
import sys
import json
import argparse
import getpass
import importlib
import ipaddress

if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(BASE_DIR, "config", "device_config.json")
FIRMWARE_DIR = os.path.join(BASE_DIR, "firmware")
REPORT_DIR = os.path.join(BASE_DIR, "reports")
LOG_DIR = os.path.join(BASE_DIR, "logs")
MAX_ROUTERS = 6

DEFAULT_CONFIG = {
    "hostname": "192.168.2.1",
    "port": 22,
    "username": "root",
    "password": "",
    "passwords": {},
    "scan_ips": ["192.168.2.1", "192.168.16.254"],
    "routers": [],
    "remote_firmware_directory": "/tmp",
    "reboot_timeout": 480,
    "flash_write_timeout": 90,
    "skip_upload_if_same_size": True,
    "auto_run_on_start": True,
    "auto_save_sim_config": True,
    "query_modem_at": False,
    "detect_wait_seconds": 100,
    "post_flash_detect_wait_seconds": 150,
    # routers that share one IP (see modules/same_ip.py)
    "routers_per_ip": 1,
    "same_ip_alias_start": 10,
    "same_ip_claim_timeout": 120,
    "same_ip_restore_on_exit": True,
    "automation": {"firmware_file": ""},
    "sim": {
        "mode_key": "modemwatch.settings.auto_switch",
        "mode_auto_value": "Auto",
        "mode_manual_value": "",
        "selected_key": "modemwatch.settings.sim_switch",
        "sim1_value": "1",
        "sim2_value": "2",
        "auto_switch_key": "",
        "auto_switch_on_value": "",
        "luci_file": "/usr/lib/lua/luci/model/cbi/ltesettings.lua",
        "mirror_file": "/sbin/luascript/auto_switch.txt",
        "apply_command": "",
        "require_registration": False,
    },
}

CHECKS = [
    ("modules.ssh_manager", "SSHManager", "reconnect"),
    ("modules.file_transfer", "FileTransfer", "upload_file"),
    ("modules.firmware_manager", "FirmwareManager", "flash_log"),
    ("modules.reboot_manager", "RebootManager", "wait_down"),
    ("modules.sim_manager", "SimManager", "detect"),
    ("modules.router_info", "RouterInfo", "collect"),
    ("modules.health", "HealthCheck", "final_report"),
    ("modules.important_logs", "ImportantLogs", "show"),
    ("modules.flash_flow", "choose_file", None),
    ("modules.ui", "ask_yes_no", None),
    ("modules.output", "ThreadOutput", "emit"),
    ("modules.sim_auto", "AutoSimManager", "run_auto"),
    ("modules.router_session", "Router", "attach"),
    ("modules.same_ip", "AddressManager", "reclaim"),
    ("modules.stages", "run_pipeline", None),
    ("modules.multi_flash", "flash_all", None),
    ("modules.discovery", "auto_detect", None),
    ("modules.duplicates", "filter_specs", None),
]


def verify_modules():
    """Names the exact file if one is missing, empty or an old version."""
    for module_name, name, attr in CHECKS:
        path = "modules/" + module_name.split(".")[-1] + ".py"
        try:
            module = importlib.import_module(module_name)
        except Exception as error:
            print(f"[ERROR] {path}: {error}")
            return False
        obj = getattr(module, name, None)
        if obj is None or (attr and not hasattr(obj, attr)):
            print(f"[ERROR] {path} is missing or an old version "
                  f"(needs '{name}'). Replace the whole file.")
            return False
    return True


def load_config():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as file:
            loaded = json.load(file)
        for key, value in loaded.items():
            if isinstance(value, dict) and isinstance(config.get(key), dict):
                config[key].update(value)
            else:
                config[key] = value
    except FileNotFoundError:
        print("[WARN] Config file not found, using defaults")
    except json.JSONDecodeError as error:
        print("[WARN] Invalid config file, using defaults:", error)
    return config


def ask(prompt, default):
    value = input(f"{prompt} [{default}]: ").strip()
    return value if value else str(default)


def parse_targets(text, default_user, default_port):
    """'ip', 'ip:port' or 'user@ip:port', separated by comma or space.

    The same address more than once ('ip, ip', 'ip*2' or 'ip x2') means
    several routers that share that IP: Router 1, Router 2 ...
    """
    specs = []
    for item in re.split(r"[,\s;]+", text.strip()):
        if not item:
            continue

        multiplier = re.fullmatch(r"[x*](\d+)", item, re.I)
        if multiplier and specs:
            specs.extend([specs[-1]] * (int(multiplier.group(1)) - 1))
            continue

        repeat = 1
        star = re.fullmatch(r"(.+?)\*(\d+)", item)
        if star:
            item, repeat = star.group(1), int(star.group(2))

        user, host, port = default_user, item, default_port
        if "@" in host:
            user, host = host.rsplit("@", 1)
        if host.count(":") == 1:
            host, port_text = host.split(":")
            if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
                raise ValueError(f"bad port in '{item}'")
            port = int(port_text)
        if not host or not user:
            raise ValueError(f"bad entry '{item}'")
        specs.extend([(host, port, user)] * max(1, repeat))
    return specs


def ask_router_counts(specs, config, interactive):
    """An IP listed once may still have several routers on it (they all
    start on 192.168.2.1). The PC cannot always see that by itself, so ask
    for every private IP that was listed only once."""
    if not interactive:
        return specs

    counts = {}
    for host, port, user in specs:
        counts[(host, port)] = counts.get((host, port), 0) + 1

    default = int(config.get("routers_per_ip", 1))
    result, done = [], set()
    for spec in specs:
        key = (spec[0], spec[1])
        if key in done:
            continue
        done.add(key)
        n = counts[key]
        try:
            private = ipaddress.ip_address(spec[0]).is_private
        except ValueError:
            private = False

        if n == 1 and private:
            answer = ask(f"How many routers are connected with the IP "
                         f"{spec[0]}?", default)
            n = int(answer) if answer.isdigit() and int(answer) >= 1 else 1
        result.extend([spec] * n)
    return result


def choose_targets(args, config, port):
    """Returns the text with the router addresses to test."""
    if args.ip:
        return args.ip

    from modules.discovery import auto_detect

    if args.auto:
        return auto_detect(config, port, MAX_ROUTERS)

    print("\nTest mode:")
    print("  1. Single router (any IP)")
    print(f"  2. Multiple routers (max {MAX_ROUTERS}, any IPs; type the "
          "same IP twice for two routers on one IP)")
    print("  3. Auto-detect (finds routers on the preset IPs or any "
          "subnet/range)")
    mode = ask("Choose", "3")

    if mode == "3":
        return auto_detect(config, port, MAX_ROUTERS)
    if mode == "2":
        default_text = ", ".join(config["routers"])
        if default_text:
            return ask("Router IPs, comma separated", default_text)
        return input("Router IPs, comma separated: ").strip()
    return ask("Router IP", config["hostname"])


def print_menu():
    print("\n========================================")
    print("       MAIN MANAGEMENT MENU")
    print("========================================")
    print("1. Firmware Flashing            (manual, needs confirmation)")
    print("2. Automatic SIM Detection")
    print("3. Router and Modem Information")
    print("4. Automatic SIM Configuration")
    print("5. Final Router and SIM Information")
    print("6. Important Router Logs")
    print("7. Exit")


class _Unit:
    """One connection job: a normal router or a group sharing one IP."""

    def __init__(self, label, routers):
        self.label = label
        self.routers = routers
        self.error = ""


def connect_all(routers, shared_groups, out, addr, run_parallel):
    shared = {id(r) for g in shared_groups for r in g}
    units = [_Unit(r.label, [r]) for r in routers if id(r) not in shared]
    units += [_Unit(f"Same IP {g[0].host}", g) for g in shared_groups]

    def job(unit):
        if len(unit.routers) == 1 and not unit.routers[0].shared:
            unit.routers[0].connect()
        else:
            addr.connect_group(unit.routers)

    run_parallel(units, out, job,
                 f"Connecting to {len(routers)} router(s)")


def show_routers(routers):
    print("\nRouters:")
    for rt in routers:
        if rt.connected:
            note = ""
            if rt.shared:
                others = [str(r.index) for r in routers
                          if r is not rt and r.host == rt.host
                          and r.port == rt.port]
                note = (f"  same IP as Router {', '.join(others)}; "
                        f"tested via {rt.address}"
                        + (f", MAC {rt.mac}" if rt.mac else ""))
            print(f"  {rt.label:<30}CONNECTED{note}")
        else:
            print(f"  {rt.label:<30}NOT CONNECTED ({rt.error or 'unknown'})")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--flash", action="store_true")
    parser.add_argument("--auto", action="store_true",
                        help="auto-detect routers on the preset IPs")
    parser.add_argument("--ip", help="comma separated IPs or hostnames "
                        "(repeat an IP for routers that share it)")
    parser.add_argument("--port", type=int)
    parser.add_argument("--user")
    parser.add_argument("--file")
    args = parser.parse_args()

    print("VERSION 13 (routers on the same IP as Router 1, Router 2 ...; "
          "any IP, auto-detect, duplicate address check)")

    if not verify_modules():
        return

    from modules.ui import ask_yes_no
    from modules.output import ThreadOutput
    from modules.router_session import Router
    from modules.same_ip import AddressManager
    from modules.duplicates import filter_specs
    from modules.stages import (
        run_parallel, run_pipeline, stage_detect, stage_info, stage_config,
        stage_final, stage_logs, print_summary,
    )
    from modules.multi_flash import flash_all

    config = load_config()

    print("\n========================================")
    print("   SSH FIRMWARE MANAGEMENT SYSTEM")
    print("========================================")

    default_user = args.user or config["username"]
    default_port = int(args.port or config["port"])

    text = choose_targets(args, config, default_port)
    if not text:
        return
    try:
        specs = parse_targets(text, default_user, default_port)
    except ValueError as error:
        print("[ERROR]", error)
        return

    if not specs:
        print("[ERROR] No router given.")
        return

    # --ip is used by scripts (.bat), so it never asks questions
    specs = ask_router_counts(specs, config, interactive=not args.ip)
    if len(specs) > MAX_ROUTERS:
        print(f"[ERROR] {len(specs)} routers given, the maximum is "
              f"{MAX_ROUTERS}.")
        return

    # Same IP typed once but answered by several devices -> Router 1..N.
    # One router reached through two addresses -> tested once.
    specs = filter_specs(specs, max_routers=MAX_ROUTERS)
    if not specs:
        print("[ERROR] No usable router address left.")
        return

    # passwords: per-router map, then the shared config password. A router
    # that shares an IP with another is asked for once.
    pw_map = config.get("passwords") or {}
    shared_cfg = config.get("password", "")
    saved = {}
    for h, p, u in specs:
        pw = pw_map.get(h) or shared_cfg
        if pw:
            saved[(u, h, p)] = pw

    missing = [k for k in dict.fromkeys((u, h, p) for h, p, u in specs)
               if k not in saved]
    if missing:
        if len(missing) > 1 and ask_yes_no("Use the same password for the "
                                           "remaining routers?", True):
            shared = getpass.getpass("Router password: ")
            for key in missing:
                saved[key] = shared
        else:
            for u, h, p in missing:
                saved[(u, h, p)] = getpass.getpass(
                    f"Password for {u}@{h}:{p}: ")
    else:
        print(f"\nUsing the saved password for {len(specs)} router(s): "
              + ", ".join(h for h, p, u in specs))

    total = len(specs)
    routers = [Router(h, p, u, saved[(u, h, p)], config,
                      index=number, total=total)
               for number, (h, p, u) in enumerate(specs, 1)]

    groups = {}
    for rt in routers:
        groups.setdefault((rt.host, rt.port), []).append(rt)
    shared_groups = [g for g in groups.values() if len(g) > 1]

    out = ThreadOutput(sys.stdout, LOG_DIR)
    sys.stdout = out
    addr = AddressManager(config, out)
    for group in shared_groups:
        addr.register(group)

    ctx = {
        "config": config, "out": out, "addr": addr,
        "report_dir": REPORT_DIR, "log_dir": LOG_DIR,
        "base_dir": BASE_DIR, "firmware_dir": FIRMWARE_DIR,
    }

    try:
        connect_all(routers, shared_groups, out, addr, run_parallel)
        connected = [r for r in routers if r.connected]
        show_routers(routers)
        if not connected:
            print("\n[ERROR] No router could be reached.")
            return

        # STEP 1: the flash question comes first
        flashed = []
        want_flash = args.flash or ask_yes_no(
            "\nFlash firmware now? (this is the only manual step)", False)
        if want_flash:
            try:
                flashed = flash_all(routers, ctx, preset=args.file)
            except KeyboardInterrupt:
                print("\n[INFO] Flashing stopped")

        # STEP 2: everything else is automatic, logs come last
        if config.get("auto_run_on_start", True):
            rest = [r for r in routers if r.connected and r not in flashed]
            if rest:
                try:
                    run_pipeline(rest, ctx)
                except KeyboardInterrupt:
                    print("\n[INFO] Automatic test stopped")

        detect_wait = int(config.get("detect_wait_seconds", 100))

        while True:
            print_menu()
            choice = input("\nEnter your choice: ").strip()
            live = [r for r in routers if r.connected]

            try:
                if choice == "1":
                    flash_all(routers, ctx)
                elif choice == "2":
                    run_parallel(live, out,
                                 lambda r: stage_detect(r, detect_wait),
                                 "SIM detection")
                elif choice == "3":
                    run_parallel(live, out,
                                 lambda r: stage_info(r, config),
                                 "Router and modem information")
                elif choice == "4":
                    run_parallel(live, out,
                                 lambda r: stage_config(r, detect_wait,
                                                        False),
                                 "SIM configuration")
                elif choice == "5":
                    run_parallel(live, out,
                                 lambda r: stage_final(r, REPORT_DIR),
                                 "Final router and SIM information")
                    print_summary(routers)
                elif choice == "6":
                    run_parallel(live, out, stage_logs,
                                 "Important router logs")
                elif choice == "7":
                    print("[INFO] Exiting application")
                    break
                else:
                    print("[ERROR] Invalid choice")
            except KeyboardInterrupt:
                print("\n[INFO] Stopped")

    except KeyboardInterrupt:
        print("\n[INFO] Application interrupted")
    except Exception as error:
        print("[ERROR] Application:", error)
    finally:
        # give the shared IP back to the routers that were moved off it
        if config.get("same_ip_restore_on_exit", True):
            for rt in routers:
                try:
                    addr.restore(rt)
                except Exception:
                    pass
        for rt in routers:
            with out.bind(rt.label):
                rt.ssh.close()
        sys.stdout = out.real
        out.close()


if __name__ == "__main__":
    main()