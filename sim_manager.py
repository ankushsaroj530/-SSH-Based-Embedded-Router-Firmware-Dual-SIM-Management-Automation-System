import json
import os
import re
import shlex
import time

from modules.ui import ask_yes_no

READY = "READY"
NOT_READY = "NOT READY"
UNKNOWN = "UNKNOWN"

# Never wait longer than this for modemwatch, whatever the config says.
MAX_WAIT_SECONDS = 45
POLL_SECONDS = 2

STATE_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config", "applied_sim_config.json",
)

NON_ASCII = re.compile(r"[^\x00-\x7F]+")
LOG_TIME = re.compile(
    r"^\w{3}\s+\w{3}\s+\d+\s+(\d{2}:\d{2}:\d{2})\s+\d{4}\s+\S+\s+(.*)$"
)
R_CUR = re.compile(r"current sim is\s*(\d)", re.I)
R_SET = re.compile(r"sim set to\s*(\d)", re.I)
R_IMSI = re.compile(r"sim(\d)\s+imsi:\s*(\d+)", re.I)
R_CARRIER = re.compile(r"sim(\d)\s+carrier:\s*(.+)", re.I)
R_IMEI = re.compile(r"imei:\s*(\d{14,17})", re.I)
R_NOT_CONN = re.compile(r"not connected to a network|not registered", re.I)
R_CONN = re.compile(r"connected to", re.I)
R_READY = re.compile(r"^sim ready\b|inserted and ready", re.I)
R_NOT_READY = re.compile(r"^sim not ready", re.I)

# Text modemwatch may leave in /tmp/carrierN.txt when there is no carrier.
NO_CARRIER = re.compile(
    r"^(n/?a|none|null|unknown|no[\s_-]*(sim|service|network|carrier)|"
    r"not\s+(available|connected|registered)|-+|0)$", re.I)


def modemwatch_text(line):
    """Returns (router_time, clean_message) for one logread line."""
    line = line.strip()
    match = LOG_TIME.match(line)
    stamp, rest = (match.group(1), match.group(2)) if match else ("", line)
    rest = NON_ASCII.sub("", rest)
    if "[modemwatch]" in rest:
        rest = rest.split("[modemwatch]", 1)[1]
    return stamp, rest.strip()


def parse_modemwatch(lines):
    """Latest per-SIM picture from real modemwatch log lines. Only the
    labelled lines (Sim1 IMSI, Sim2 IMSI ...) decide whether a slot holds
    a card."""
    sims = {
        n: {"imsi": None, "inserted": None, "ready": None,
            "registered": None, "carrier": None, "seen": "", "source": ""}
        for n in (1, 2)
    }
    current = None
    imei = None

    for line in lines:
        stamp, text = modemwatch_text(line)
        if not text:
            continue

        match = R_CUR.search(text) or R_SET.search(text)
        if match:
            current = int(match.group(1))
            continue

        match = R_IMSI.search(text)
        if match:
            number, imsi = int(match.group(1)), match.group(2)
            if number in sims:
                empty = set(imsi) == {"0"}
                current = number
                sims[number]["imsi"] = None if empty else imsi
                sims[number]["inserted"] = not empty
                sims[number]["seen"] = stamp
                sims[number]["source"] = "modemwatch log"
            continue

        match = R_CARRIER.search(text)
        if match:
            number = int(match.group(1))
            if number in sims:
                sims[number]["carrier"] = match.group(2).strip()
            continue

        match = R_IMEI.search(text)
        if match:
            imei = match.group(1)
            continue

        if current in sims:
            if R_NOT_READY.search(text):
                sims[current]["ready"] = False
            elif R_READY.search(text):
                sims[current]["ready"] = True
            elif R_NOT_CONN.search(text):
                sims[current]["registered"] = False
            elif R_CONN.match(text):
                sims[current]["registered"] = True

    return {"sims": sims, "current": current, "imei": imei}


def merge_files(data, extras):
    """Adds what modemwatch wrote to /tmp (carrier1.txt, carrier2.txt,
    imei.txt). Only positive evidence is used: a real carrier name means
    a card is there. It never overrides what the log already said."""
    for number in (1, 2):
        text = NON_ASCII.sub("", extras.get(f"C{number}", "")).strip()
        if not text or NO_CARRIER.match(text):
            continue
        st = data["sims"][number]
        if st["carrier"] is None:
            st["carrier"] = text
        if st["inserted"] is None:
            st["inserted"] = True
            st["source"] = f"/tmp/carrier{number}.txt"

    imei = extras.get("IMEI", "").strip()
    if data["imei"] is None and re.fullmatch(r"\d{14,17}", imei):
        data["imei"] = imei
    return data


def compute_labels(data, require_registration=False):
    """Fills detection / readiness / registration for each SIM."""
    for number in (1, 2):
        st = data["sims"][number]

        if st["inserted"] is None:
            st["detection"] = UNKNOWN
        else:
            st["detection"] = "INSERTED" if st["inserted"] \
                else "NOT INSERTED"

        if st["inserted"] is False or st["ready"] is False:
            st["readiness"] = NOT_READY
        elif st["inserted"] is True:
            st["readiness"] = READY
        else:
            st["readiness"] = UNKNOWN

        if st["inserted"] is False:
            st["registration"] = "N/A"
        elif st["registered"] is True:
            st["registration"] = "REGISTERED"
        elif st["registered"] is False:
            st["registration"] = "NOT REGISTERED"
        else:
            st["registration"] = UNKNOWN

        if st["inserted"] is None:
            st["label"] = UNKNOWN
            st["reason"] = "modemwatch has not reported this SIM yet"
        elif st["inserted"] is False:
            st["label"] = NOT_READY
            st["reason"] = "no SIM card found"
        elif st["ready"] is False:
            st["label"] = NOT_READY
            st["reason"] = "modemwatch reported the SIM as not ready"
        elif require_registration and st["registered"] is not True:
            st["label"] = NOT_READY
            st["reason"] = "not registered on the network"
        else:
            st["label"] = READY
            st["reason"] = ""
    return {n: data["sims"][n]["label"] for n in (1, 2)}


def _block(text, name):
    """Text of one LuCI option, from its name to the next option."""
    index = text.find('"%s"' % name)
    if index < 0:
        return ""
    rest = text[index + len(name) + 2:]
    match = re.search(r":(?:tab)?option\(", rest)
    return rest[:match.start()] if match else rest


def _values(block):
    return re.findall(r":value\(\s*[\"']([^\"']*)[\"']", block or "")


class SimManager:

    def __init__(self, ssh_manager, config):
        self.ssh = ssh_manager
        self.config = config
        self.host = ""
        self.last_states = None
        self.last_applied = None
        self.last_result = None

    @property
    def cfg(self):
        return self.config["sim"]

    def _run(self, command, timeout=30):
        return self.ssh.execute_command(command, timeout=timeout)

    def uci_get(self, key):
        if not key:
            return None
        status, out, err = self._run("uci -q get " + shlex.quote(key))
        return out.strip() if status == 0 else None

    def any_ready(self, data):
        return any(data["sims"][n]["label"] == READY for n in (1, 2))

    # ---------- detection (modemwatch log + the files it writes) ----------
    def _history(self):
        """One SSH call: router time, modemwatch's /tmp files, its log."""
        status, out, err = self._run(
            'date +%H:%M:%S; '
            'echo "@@C1=$(cat /tmp/carrier1.txt 2>/dev/null)"; '
            'echo "@@C2=$(cat /tmp/carrier2.txt 2>/dev/null)"; '
            'echo "@@IMEI=$(cat /tmp/imei.txt 2>/dev/null)"; '
            "logread 2>/dev/null | grep -i modemwatch | tail -n 800",
            timeout=20,
        )
        lines = out.splitlines()
        router_time = lines[0].strip() if lines else ""
        extras, log_lines = {}, []
        for line in lines[1:]:
            if line.startswith("@@"):
                key, _, value = line[2:].partition("=")
                extras[key] = value.strip()
            else:
                log_lines.append(line)
        return router_time, log_lines, extras

    def detect(self, wait=0, announce=False):
        require = bool(self.cfg.get("require_registration", False))
        wait = max(0, min(int(wait), MAX_WAIT_SECONDS))
        started = time.time()
        last_note = 0

        while True:
            router_time, lines, extras = self._history()
            data = merge_files(parse_modemwatch(lines), extras)
            known = all(data["sims"][n]["inserted"] is not None
                        for n in (1, 2))
            elapsed = time.time() - started
            if known or elapsed >= wait:
                break
            if announce and elapsed - last_note >= 10:
                last_note = elapsed
                print(f"[WAIT] {int(elapsed)}s of {wait}s, waiting for "
                      "modemwatch to report both SIMs...")
            time.sleep(POLL_SECONDS)

        compute_labels(data, require)
        data["router_time"] = router_time
        data["require_registration"] = require
        self.last_states = data
        return data

    def detect_interactive(self):
        """Fast path: read what is known now, wait once (max 45s) if the
        operator wants, then ask about any slot still unknown."""
        data = self.detect(wait=0)
        unknown = [n for n in (1, 2)
                   if data["sims"][n]["label"] == UNKNOWN]
        if not unknown:
            return data

        wait_total = min(int(self.cfg.get("detect_wait_seconds",
                                          MAX_WAIT_SECONDS)),
                         MAX_WAIT_SECONDS)
        names = " and ".join(str(n) for n in unknown)
        print(f"\nmodemwatch has not reported SIM {names} yet.")
        print("It only checks the other SIM when it switches (in Auto "
              "mode, when the current SIM is not connected).")
        if ask_yes_no(f"Wait up to {wait_total}s for it?", False):
            data = self.detect(wait=wait_total, announce=True)
            unknown = [n for n in (1, 2)
                       if data["sims"][n]["label"] == UNKNOWN]

        if unknown:
            print("\nStill not reported. Instead of waiting longer, tell "
                  "me what is in the slot:")
            for number in unknown:
                inserted = ask_yes_no(
                    f"Is a SIM card physically inserted in slot {number}?",
                    False)
                st = data["sims"][number]
                st["inserted"] = inserted
                st["source"] = "operator"
            compute_labels(data, data.get("require_registration", False))
            for number in unknown:
                st = data["sims"][number]
                st["reason"] = (st["reason"] + " (confirmed by operator, "
                                "not verified by the modem)").strip()
        return data

    # ---------- reading the real choices from the LuCI page ----------
    def _luci_text(self):
        path = self.cfg.get("luci_file", "")
        if path:
            status, out, err = self._run(
                "cat " + shlex.quote(path) + " 2>/dev/null")
            if status == 0 and out.strip():
                return path, out
        status, out, err = self._run(
            "grep -rl auto_switch /usr/lib/lua/luci/model/cbi "
            "2>/dev/null | head -n 1")
        found = out.strip()
        if found:
            status, out, err = self._run("cat " + shlex.quote(found))
            if status == 0:
                return found, out
        return "", ""

    def resolve_values(self):
        cfg = self.cfg
        path, text = self._luci_text()
        selected_name = (cfg.get("selected_key", "").split(".")[-1]
                         or "sim_switch")

        mode_vals = _values(_block(text, "auto_switch")) if text else []
        sim_vals = _values(_block(text, selected_name)) if text else []
        notes = []

        auto = next((v for v in mode_vals if v.lower() == "auto"),
                    cfg.get("mode_auto_value") or "Auto")
        others = [v for v in mode_vals if v.lower() != "auto"]

        manual = None
        wanted = cfg.get("mode_manual_value", "")
        if wanted and wanted in others:
            manual = wanted
        elif len(others) == 1:
            manual = others[0]
        elif len(others) > 1:
            print("\nThe router offers these SIM Switching choices besides "
                  "Auto:")
            for number, value in enumerate(others, 1):
                print(f"  {number}. {value}")
            pick = input("Which one means manual SIM selection? Number: "
                         ).strip()
            if pick.isdigit() and 1 <= int(pick) <= len(others):
                manual = others[int(pick) - 1]
        if manual:
            notes.append(f'Manual value "{manual}" read from {path}')

        sim1 = cfg.get("sim1_value", "")
        sim2 = cfg.get("sim2_value", "")
        confirmed = False
        if sim_vals:
            if sim1 in sim_vals and sim2 in sim_vals:
                confirmed = True
            elif len(sim_vals) == 2:
                print(f'\nThe router lists "{sim_vals[0]}" and '
                      f'"{sim_vals[1]}" for Selected SIM.')
                if ask_yes_no(f'Is "{sim_vals[0]}" SIM 1 and '
                              f'"{sim_vals[1]}" SIM 2?', False):
                    sim1, sim2 = sim_vals
                    confirmed = True

        return {"auto": auto, "manual": manual, "sim1": sim1, "sim2": sim2,
                "sim_confirmed": confirmed, "notes": notes, "source": path,
                "mode_values": mode_vals}

    # ---------- saving ----------
    def _write_raw(self, path, raw):
        return self._run("printf '%s' " + shlex.quote(raw) + " > " +
                         shlex.quote(path))

    def _mirror_plan(self, new_mode_value):
        path = self.cfg.get("mirror_file", "")
        if not path:
            return None
        status, out, err = self._run("cat " + shlex.quote(path) +
                                     " 2>/dev/null")
        if status != 0:
            return None
        old_uci = self.uci_get(self.cfg.get("mode_key", ""))
        if out.strip() != (old_uci or ""):
            print(f"[INFO] {path} holds '{out.strip()}' which differs from "
                  "the UCI value, so it will not be touched.")
            return None
        new_raw = new_mode_value + ("\n" if out.endswith("\n") else "")
        return {"path": path, "old_raw": out, "new_raw": new_raw}

    def _restore(self, old, packages, mirror):
        for key, value in old.items():
            if value is None:
                self._run("uci -q delete " + shlex.quote(key))
            else:
                self._run("uci set " + shlex.quote(f"{key}={value}"))
        for package in packages:
            self._run("uci commit " + shlex.quote(package))
        if mirror:
            self._write_raw(mirror["path"], mirror["old_raw"])

    def _write_and_verify(self, changes, mirror):
        q = shlex.quote
        messages = []
        packages = sorted({key.split(".")[0] for key, _ in changes})
        old = {key: self.uci_get(key) for key, _ in changes}

        for key, value in changes:
            status, out, err = self._run("uci set " + q(f"{key}={value}"))
            if status != 0:
                messages.append("uci set failed: " + (err or out).strip())
                for package in packages:
                    self._run("uci revert " + q(package))
                return False, messages

        for package in packages:
            status, out, err = self._run("uci commit " + q(package))
            if status != 0:
                messages.append("uci commit failed: " + (err or out).strip())
                self._restore(old, packages, None)
                return False, messages

        if mirror:
            status, out, err = self._write_raw(mirror["path"],
                                               mirror["new_raw"])
            if status != 0:
                messages.append("Could not write " + mirror["path"])
                self._restore(old, packages, mirror)
                return False, messages

        self._run("sync")

        problems = []
        for key, value in changes:
            if self.uci_get(key) != value:
                problems.append(f"{key} != {value}")
        for package in packages:
            _, out, _ = self._run("uci changes " + q(package))
            if out.strip():
                problems.append("uncommitted changes remain in " + package)
        if mirror:
            _, out, _ = self._run("cat " + q(mirror["path"]))
            if out.strip() != mirror["new_raw"].strip():
                problems.append(mirror["path"] + " content differs")

        if problems:
            messages.append("Verification failed: " + "; ".join(problems))
            self._restore(old, packages, mirror)
            return False, messages

        apply_command = self.cfg.get("apply_command", "")
        if apply_command:
            status, out, err = self._run(apply_command, timeout=120)
            if status != 0:
                messages.append("Apply command failed (settings are "
                                "saved): " + (err or out).strip())
        return True, messages

    def _persist(self, changes, mirror):
        record = {
            "changes": [list(c) for c in changes],
            "mirror": ({"path": mirror["path"],
                        "value": mirror["new_raw"].strip()}
                       if mirror else None),
        }
        self.last_applied = record
        try:
            store = {}
            if os.path.isfile(STATE_FILE):
                with open(STATE_FILE, "r", encoding="utf-8") as file:
                    store = json.load(file)
            store[self.host or "default"] = record
            with open(STATE_FILE, "w", encoding="utf-8") as file:
                json.dump(store, file, indent=4)
        except (OSError, ValueError):
            pass

    def verify_saved(self):
        """None if nothing was ever saved by this tool, [] if all values
        are still on the router, otherwise a list of problems."""
        record = self.last_applied
        if record is None:
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as file:
                    record = json.load(file).get(self.host or "default")
            except (OSError, ValueError):
                record = None
        if not record:
            return None

        problems = []
        for key, value in record["changes"]:
            now = self.uci_get(key)
            if now != value:
                problems.append(f"{key} is {now!r}, expected {value!r}")
        mirror = record.get("mirror")
        if mirror:
            _, out, _ = self._run("cat " + shlex.quote(mirror["path"]))
            if out.strip() != mirror["value"]:
                problems.append(f"{mirror['path']} is {out.strip()!r}, "
                                f"expected {mirror['value']!r}")
        return problems

    # ---------- the automatic configuration (menu option 5) ----------
    def run_auto_config(self):
        print("\n========================================")
        print("     AUTOMATIC SIM CONFIGURATION")
        print("========================================")

        data = self.detect_interactive()
        result = {"data": data, "ok": False, "applied": False,
                  "case": "", "lines": [], "mode": None, "selected": None}
        self.last_result = result
        self.print_report({"data": data, "lines": []})

        labels = {n: data["sims"][n]["label"] for n in (1, 2)}

        if UNKNOWN in labels.values():
            print("\nThe state of both SIMs could not be read, so nothing "
                  "was changed.")
            result["case"] = "UNKNOWN"
            return result

        ready1 = labels[1] == READY
        ready2 = labels[2] == READY

        if not (ready1 or ready2):
            print("\nSIM 1 NOT READY\nSIM 2 NOT READY\n")
            print("No SIM configuration applied.")
            print("Please check SIM cards and network.")
            result["case"] = "D"
            return result

        cfg = self.cfg
        values = self.resolve_values()

        if ready1 and ready2:
            result["case"] = "C"
            changes = [(cfg["mode_key"], values["auto"])]
            if cfg.get("auto_switch_key") and cfg.get("auto_switch_on_value"):
                changes.append((cfg["auto_switch_key"],
                                cfg["auto_switch_on_value"]))
            mode_text, selected_text = "AUTO", "AUTOMATIC"
            extra = ["Automatic SIM Switching: ENABLED"]
            title = "Both SIMs are ready: save AUTO mode"
        else:
            number = 1 if ready1 else 2
            result["case"] = "A" if number == 1 else "B"
            if not values["manual"]:
                print("\nCould not find the manual-mode value in the "
                      "router's LuCI page, so nothing was saved.")
                print("Send me the output of:")
                print("  sed -n 50,90p", cfg.get("luci_file", ""))
                return result
            changes = [(cfg["mode_key"], values["manual"]),
                       (cfg["selected_key"], values[f"sim{number}"])]
            mode_text, selected_text = "MANUAL", f"SIM {number}"
            extra = []
            title = f"Only SIM {number} is ready: save MANUAL mode, " \
                    f"select SIM {number}"
            if not values["sim_confirmed"]:
                print(f'\n[WARN] The router does not list "'
                      f'{values["sim" + str(number)]}" for SIM {number}; '
                      "this value comes from your config file.")

        mirror = self._mirror_plan(changes[0][1])

        print(f"\n{title}")
        for note in values["notes"]:
            print("  note:", note)
        print("Planned changes (nothing is saved until you confirm):")
        for key, value in changes:
            print(f"  {key}: {self.uci_get(key)!r} -> {value!r}")
        if mirror:
            print(f"  {mirror['path']}: {mirror['old_raw'].strip()!r} -> "
                  f"{mirror['new_raw'].strip()!r}")

        if not ask_yes_no("Save this configuration on the router?", False):
            print("[INFO] Nothing was changed.")
            result["case"] += " (declined)"
            return result

        ok, messages = self._write_and_verify(changes, mirror)
        for message in messages:
            print("[INFO]" if ok else "[ERROR]", message)

        if not ok:
            print("[FAIL] Configuration was not saved. Old values restored.")
            return result

        self._persist(changes, mirror)
        result.update(ok=True, applied=True, mode=mode_text,
                      selected=selected_text)

        print(f"\nSIM 1 {labels[1]}")
        print(f"SIM 2 {labels[2]}\n")
        if mode_text == "MANUAL":
            print(f"Selected SIM: {selected_text}")
        print(f"SIM Mode: {mode_text}")
        for line in extra:
            print(line)
        print("\nConfiguration Saved Successfully")
        print("(read back and verified on the router)")
        return result

    # ---------- printing ----------
    def print_report(self, report, info=None):
        data = report["data"]

        print("\n========================================")
        print("          SIM STATUS")
        print("========================================")
        print("Detection = card present, Readiness = SIM unlocked, "
              "Registration = on the mobile network\n")

        for number in (1, 2):
            st = data["sims"][number]
            print(f"SIM {number}  ({st['label']})")
            print(f"  Detection    : {st['detection']}")
            print(f"  Readiness    : {st['readiness']}")
            print(f"  Registration : {st['registration']}")
            print(f"  Operator     : {st['carrier'] or 'NOT AVAILABLE'}")
            if st["imsi"]:
                print(f"  IMSI         : {st['imsi']}")
            if st["label"] != READY and st["reason"]:
                print(f"  Reason       : {st['reason']}")
            elif st.get("source") == "operator":
                print("  Source       : confirmed by operator")
            if st["seen"]:
                print(f"  Last report  : {st['seen']} (router time now "
                      f"{data.get('router_time') or '?'})")
            print()

        current = data["current"]
        print("Active SIM     :", f"SIM {current}" if current
              else "NOT AVAILABLE")
        print("Modem IMEI     :", data["imei"] or "NOT AVAILABLE")
        if info is not None and self.any_ready(data):
            device, mac = info.wan_interface_and_mac()
            print("WAN MAC        :",
                  f"{mac} ({device})" if mac else "NOT AVAILABLE")

        for line in report.get("lines", []):
            print(line)
        print("\n========================================")