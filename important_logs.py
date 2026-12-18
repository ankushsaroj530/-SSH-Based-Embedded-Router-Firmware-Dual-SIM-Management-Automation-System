import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from modules.sim_manager import NON_ASCII, LOG_TIME

R = re.I

CATEGORIES = [
    ("Modem errors", re.compile(
        r"(modem|usb|ttyusb|cdc-wdm|qmi|gtdualsim).*(error|fail|timeout|"
        r"disconnect|reset)|(error|fail|timeout).*(modem|ttyusb|cdc-wdm)", R)),
    ("SIM errors", re.compile(
        r"no sim|sim not ready|not inserted|cme error|"
        r"(sim|imsi|cpin).*(error|fail)", R)),
    ("Configuration errors", re.compile(
        r"(uci|config|luci|lua).*(error|fail|invalid|cannot|parse)|"
        r"traceback|attempt to (index|call|compare|concatenate)", R)),
    ("SIM switching", re.compile(
        r"switch|sim set to|selecting sim|sim setting to|toggle|auto mode|"
        r"manual mode", R)),
    ("SIM detection", re.compile(
        r"imsi|sim detected|sim ready|inserted|current sim|checking current "
        r"sim", R)),
    ("Network registration", re.compile(
        r"registered|registration|connected to|not connected|carrier|"
        r"operator", R)),
    ("Modem initialization", re.compile(
        r"modem|ttyusb|cdc-wdm|option1|qmi|autoconnect|apn|pdp", R)),
    ("WAN connection", re.compile(
        r"netifd|\bwan\b|dhcp|pppd|ifup|ifdown|link (is )?(up|down)|"
        r"default route|setting routes|me up", R)),
]

BOOT_LINE = re.compile(
    r"Linux version|Kernel command line|Booting|squashfs|jffs2|overlay|"
    r"procd|init:|Starting|New USB device found|Product:|Manufacturer:", R)

PER_CATEGORY = 8


def _clean(line):
    line = line.strip()
    match = LOG_TIME.match(line)
    if match:
        stamp, rest = match.group(1), match.group(2)
    else:
        stamp, rest = "", line
    rest = NON_ASCII.sub("", rest)
    rest = rest.replace("root:", "").replace("[modemwatch]", "").strip()
    return (f"[{stamp}] " if stamp else "") + rest


class ImportantLogs:

    def __init__(self, ssh_manager, live_logs):
        self.ssh = ssh_manager
        self.live = live_logs

    def _fetch(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_sys = pool.submit(self.ssh.execute_command,
                                "logread 2>/dev/null | tail -n 4000", 30)
            f_boot = pool.submit(self.ssh.execute_command,
                                 "dmesg 2>/dev/null | head -n 600", 30)
            return f_sys.result()[1], f_boot.result()[1]

    @staticmethod
    def _collapse(lines):
        out = []
        for line in lines:
            body = re.sub(r"^\[[^\]]*\]\s*", "", line)
            if out and out[-1][1] == body:
                out[-1][2] += 1
            else:
                out.append([line, body, 1])
        return [f"{l}  (x{c})" if c > 1 else l for l, _, c in out]

    def show(self):
        print("\nCollecting router logs...")
        system_log, boot_log = self._fetch()

        groups = OrderedDict((name, []) for name, _ in CATEGORIES)
        for raw in system_log.splitlines():
            clean = _clean(raw)
            if not clean:
                continue
            for name, pattern in CATEGORIES:
                if pattern.search(clean):
                    groups[name].append(clean)
                    break

        boot = [NON_ASCII.sub("", l).strip()
                for l in boot_log.splitlines() if BOOT_LINE.search(l)]

        print("\n========================================")
        print("        IMPORTANT ROUTER LOGS")
        print("========================================")

        print("\n--- Firmware boot messages (first lines of the boot log) ---")
        for line in boot[:12] or ["(none found)"]:
            print(" ", line)

        for name, lines in groups.items():
            print(f"\n--- {name} ---")
            if not lines:
                print("  (nothing logged)")
                continue
            for line in self._collapse(lines)[-PER_CATEGORY:]:
                print(" ", line)

        print("\n========================================")
        self._menu(system_log, boot_log)

    def _menu(self, system_log, boot_log):
        while True:
            print("\n  F = full system log    D = full kernel/boot log")
            print("  L = follow live        Enter = back")
            choice = input("Choose: ").strip().lower()

            if not choice:
                return

            if choice == "f":
                count = input("How many recent lines? [200, 'all']: "
                              ).strip().lower()
                lines = system_log.splitlines()
                if count != "all":
                    amount = int(count) if count.isdigit() else 200
                    lines = lines[-amount:]
                for line in lines:
                    print(NON_ASCII.sub("", line))

            elif choice == "d":
                for line in boot_log.splitlines():
                    print(NON_ASCII.sub("", line))

            elif choice == "l":
                self.live.run()

            else:
                print("[ERROR] Invalid choice")