import os
import re
import socket
from collections import deque
from datetime import datetime

import paramiko

from modules.sim_manager import (
    NON_ASCII, LOG_TIME, READY, parse_modemwatch, modemwatch_text,
    compute_labels,
)

os.system("")  # enables ANSI colours in Windows CMD

RESET = "\033[0m"
DIM = "\033[2m"
BOLD = "\033[1m"
GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
CYAN = "\033[36m"
MAGENTA = "\033[35m"

STYLE = {
    "OK": (GREEN, "[ OK ]"),
    "BAD": (RED, "[FAIL]"),
    "WARN": (YELLOW, "[WARN]"),
    "ACT": (MAGENTA, "[ACT ]"),
    "INFO": (CYAN, "[INFO]"),
}


def _imsi(m):
    number, imsi = m.group(1), m.group(2)
    if set(imsi) == {"0"}:
        return "BAD", f"SIM {number}: no SIM card found (IMSI is empty)"
    return "OK", f"SIM {number}: card detected, IMSI {imsi}"


def _r(pattern, func):
    return re.compile(pattern, re.I), func


# First match wins. A function returning None hides the line.
RULES = [
    _r(r"^sim raw", lambda m: None),
    _r(r"^checking current sim", lambda m: None),
    _r(r"^sim setting to|^selecting sim", lambda m: None),
    _r(r"^no sim detected",
       lambda m: ("BAD", "No SIM detected - check the SIM card")),
    _r(r"^no sim\b", lambda m: None),
    _r(r"current sim is\s*(\d)",
       lambda m: ("INFO", f"Active SIM is SIM {m.group(1)}")),
    _r(r"sim set to\s*(\d)",
       lambda m: ("ACT", f"SIM {m.group(1)} is now selected")),
    _r(r"^switching to sim\s*(\d)",
       lambda m: ("ACT", f"Switching to SIM {m.group(1)}")),
    _r(r"^waiting for modem",
       lambda m: ("INFO", "Waiting for the modem to get ready")),
    _r(r"^setting autoconnect",
       lambda m: ("INFO", "Auto-connect enabled")),
    _r(r"^sim ready", lambda m: ("OK", "SIM is READY")),
    _r(r"^sim not ready", lambda m: ("BAD", "SIM is NOT READY")),
    _r(r"^sim(\d) imsi:\s*(\d+)", _imsi),
    _r(r"^sim imsi:\s*(\d+)",
       lambda m: ("INFO", f"SIM IMSI {m.group(1)}")),
    _r(r"^sim(\d) carrier:\s*(.+)",
       lambda m: ("INFO", f"SIM {m.group(1)} carrier: {m.group(2)}")),
    _r(r"^setting (\w+) apn",
       lambda m: ("INFO", f"Applying {m.group(1)} APN settings")),
    _r(r"^pdp profile already (.+)",
       lambda m: ("INFO", f"APN profile already set ({m.group(1)})")),
    _r(r"^not registered after (\d+)s",
       lambda m: ("WARN",
                  f"Not registered on the network after {m.group(1)}s")),
    _r(r"^me up", lambda m: ("INFO", "Modem is up, setting routes")),
    _r(r"function executed successfully",
       lambda m: ("OK", "Function executed successfully")),
    _r(r"^checking modem status",
       lambda m: ("INFO", "Checking modem status...")),
    _r(r"inserted and ready",
       lambda m: ("OK", "SIM is inserted and ready")),
    _r(r"^not connected to a network",
       lambda m: ("BAD", "NOT CONNECTED to a mobile network")),
    _r(r"^connected to",
       lambda m: ("OK", "Connected to the mobile network")),
    _r(r"^imei:\s*(\d+)",
       lambda m: ("INFO", f"Modem IMEI {m.group(1)}")),
    _r(r"^waiting (\d+) seconds for next execution",
       lambda m: ("INFO", f"Next check in {m.group(1)} s")),
    _r(r"auto mode switch enabled",
       lambda m: ("OK", "Auto SIM switching is ENABLED")),
    _r(r"manual mode",
       lambda m: ("INFO", "Manual mode is ENABLED")),
    _r(r"^(\w+) sim$",
       lambda m: ("INFO", f"Operator profile: {m.group(1)}")),
]

STATUS_TRIGGER = re.compile(
    r"^(sim\d imsi|connected to|not connected|checking modem status|"
    r"sim set to|current sim)", re.I
)


def translate(text):
    for pattern, func in RULES:
        match = pattern.search(text)
        if match:
            return func(match)
    return "INFO", text


def label_colour(label):
    return GREEN if label == READY else RED


class LiveLogs:
    """Streams real router logs and explains them. Nothing is invented."""

    def __init__(self, ssh_manager, sim_manager, router_info):
        self.ssh = ssh_manager
        self.sim = sim_manager
        self.info = router_info
        self._reset()

    def _reset(self):
        self.history = deque(maxlen=800)
        self.last_key = None
        self.repeat = 0
        self.last_status = None
        self.last_device = None
        self.wan = (None, None)
        self.easy = True
        self.require = bool(self.sim.cfg.get("require_registration", False))

    # ---------- output ----------
    def _line(self, stamp, level, message):
        colour, mark = STYLE[level]
        print(f"{colour}[{stamp}] {mark} {message}{RESET}", flush=True)

    def _flush_repeat(self):
        if self.repeat > 1:
            print(f"{DIM}           ... repeated {self.repeat - 1} more "
                  f"time(s){RESET}", flush=True)
        self.repeat = 0

    def _emit(self, stamp, level, message):
        key = (level, message)
        if key == self.last_key:
            self.repeat += 1
            if self.repeat == 1:
                print(f"{DIM}           (same message repeating, "
                      f"further repeats are hidden){RESET}", flush=True)
            return
        self._flush_repeat()
        self.last_key = key
        self._line(stamp, level, message)

    def _status(self, stamp):
        data = parse_modemwatch(self.history)
        labels = compute_labels(data, self.require)
        current = data["current"]
        registered = (data["sims"][current]["registered"]
                      if current in data["sims"] else None)
        key = (current, labels[1], labels[2], registered, data["imei"])
        if key == self.last_status:
            return
        self.last_status = key
        self._flush_repeat()
        self.last_key = None

        def describe(number):
            st = data["sims"][number]
            text = f"SIM {number}: {labels[number]}"
            if labels[number] == READY and st["carrier"]:
                text += f" ({st['carrier']})"
            elif st["inserted"] is False:
                text += " (no card)"
            return label_colour(labels[number]) + text + RESET

        network = {True: GREEN + "CONNECTED", False: RED + "NOT CONNECTED",
                   None: YELLOW + "unknown"}[registered] + RESET
        active = f"SIM {current}" if current else "unknown"

        print(f"{BOLD}[{stamp}] ==> STATUS{RESET}  Active: {active} | "
              f"{describe(1)} | {describe(2)} | Network: {network}",
              flush=True)

        if any(l == READY for l in labels.values()):
            device, mac = self.wan
            dev_key = (data["imei"], mac)
            if dev_key != self.last_device:
                self.last_device = dev_key
                print(f"{BOLD}[{stamp}] ==> DEVICE{RESET}  IMEI: "
                      f"{data['imei'] or 'not in log yet'} | WAN MAC: "
                      f"{mac or 'not available'}"
                      f"{' (' + device + ')' if device else ''}",
                      flush=True)

    def _handle(self, raw):
        raw = raw.rstrip()
        if not raw:
            return

        if not self.easy:
            match = LOG_TIME.match(raw)
            stamp = match.group(1) if match else datetime.now().strftime(
                "%H:%M:%S")
            body = match.group(2) if match else raw
            print(f"[{stamp}] {NON_ASCII.sub('', body)}", flush=True)
            return

        if "modemwatch" not in raw.lower():
            return

        self.history.append(raw)
        stamp, text = modemwatch_text(raw)
        if not text:
            return
        stamp = stamp or datetime.now().strftime("%H:%M:%S")

        result = translate(text)
        if result is not None:
            self._emit(stamp, result[0], result[1])

        if STATUS_TRIGGER.search(text):
            self._status(stamp)

    # ---------- run ----------
    def run(self, auto=False):
        if not self.ssh.ensure_connected():
            print("[ERROR] SSH not connected")
            return

        status, out, err = self.ssh.execute_command(
            "command -v logread", timeout=10
        )
        if status != 0:
            print("[ERROR] logread not found on the router")
            return

        self._reset()

        if not auto:
            print("\nShow:")
            print("  1. Easy-to-read modemwatch log (default)")
            print("  2. Raw system log, all lines")
            self.easy = input("Choose [1]: ").strip() != "2"

        print("\n========================================")
        print("          LIVE ROUTER LOGS")
        print("========================================")
        print("Router time is shown. Press Ctrl+C to stop.\n")

        # IMEI and WAN MAC are shown first when any SIM is ready
        seed = self.sim.detect(wait=0)
        self.wan = self.info.wan_interface_and_mac()
        if self.sim.any_ready(seed):
            device, mac = self.wan
            print(f"{BOLD}Modem IMEI : {seed['imei'] or 'not in log yet'}")
            print(f"WAN MAC    : {mac or 'not available'}"
                  f"{' (' + device + ')' if device else ''}{RESET}\n")
        else:
            print("No SIM is ready yet. IMEI and WAN MAC will be shown as "
                  "soon as a SIM is ready.\n")

        self._stream("logread -l 120 -f")
        self._flush_repeat()
        print("\n========================================")

    def _stream(self, command):
        channel = None
        buffer = ""

        try:
            transport = self.ssh.client.get_transport()
            channel = transport.open_session()
            channel.get_pty()  # closing the channel stops the remote process
            channel.settimeout(1.0)
            channel.exec_command(command)

            while True:
                try:
                    data = channel.recv(4096)
                except socket.timeout:
                    if not self.ssh.is_connected():
                        print("\n[ERROR] SSH connection lost")
                        return
                    continue

                if not data:
                    print("\n[INFO] Log stream ended")
                    return

                buffer += data.decode("utf-8", errors="replace")
                buffer = buffer.replace("\r\n", "\n").replace("\r", "\n")
                *lines, buffer = buffer.split("\n")

                for line in lines:
                    self._handle(line)

        except KeyboardInterrupt:
            print("\n[INFO] Live logging stopped")

        except (EOFError, OSError, paramiko.SSHException) as error:
            print("\n[ERROR] SSH connection lost:", error)

        finally:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass