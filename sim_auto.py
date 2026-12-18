import threading

from modules.sim_manager import (
    SimManager, READY, UNKNOWN, _block, _values, parse_modemwatch,
    compute_labels,
)
from modules.important_logs import ImportantLogs

_STATE_LOCK = threading.Lock()


class AutoSimManager(SimManager):
    """SimManager that never asks questions, so it can run for several
    routers at the same time."""

    info = None

    def _persist(self, changes, mirror):
        with _STATE_LOCK:
            super()._persist(changes, mirror)

    def resolve_values(self):
        cfg = self.cfg
        path, text = self._luci_text()
        selected_name = (cfg.get("selected_key", "").split(".")[-1]
                         or "sim_switch")

        mode_vals = _values(_block(text, "auto_switch")) if text else []
        sim_vals = _values(_block(text, selected_name)) if text else []

        auto = next((v for v in mode_vals if v.lower() == "auto"),
                    cfg.get("mode_auto_value") or "Auto")
        others = [v for v in mode_vals if v.lower() != "auto"]

        manual = None
        wanted = cfg.get("mode_manual_value", "")
        if wanted and (not others or wanted in others):
            manual = wanted
        elif len(others) == 1:
            manual = others[0]

        notes = []
        if manual:
            notes.append(f'Manual value "{manual}"'
                         + (f" (from {path})" if path else " (from config)"))
        elif len(others) > 1:
            notes.append("Several manual choices exist on the router: "
                         + ", ".join(others)
                         + ". Set mode_manual_value in the config.")

        sim1 = cfg.get("sim1_value", "")
        sim2 = cfg.get("sim2_value", "")
        if sim_vals:
            confirmed = sim1 in sim_vals and sim2 in sim_vals
        else:
            confirmed = self.uci_get(cfg.get("selected_key", "")) in (
                sim1, sim2)

        return {"auto": auto, "manual": manual, "sim1": sim1, "sim2": sim2,
                "sim_confirmed": confirmed, "notes": notes, "source": path,
                "mode_values": mode_vals}

    def run_auto(self, wait=45, data=None):
        print("Automatic SIM configuration")
        fresh = data is None
        if fresh:
            data = self.detect(wait=wait, announce=True)
            self.print_report({"data": data, "lines": []}, self.info)

        result = {"data": data, "ok": False, "applied": False, "case": "",
                  "mode": None, "selected": None, "summary": ""}
        self.last_result = result

        labels = {n: data["sims"][n]["label"] for n in (1, 2)}
        print(f"SIM 1 {labels[1]}")
        print(f"SIM 2 {labels[2]}")

        if UNKNOWN in labels.values():
            print("modemwatch has not reported both SIMs yet, so nothing "
                  "was changed.")
            result.update(case="UNKNOWN",
                          summary="NOT CHANGED (SIM state unknown)")
            return result

        ready1 = labels[1] == READY
        ready2 = labels[2] == READY

        if not (ready1 or ready2):
            print("No SIM configuration applied.")
            print("Please check SIM cards and network.")
            result.update(case="D", summary="NOT CHANGED (no SIM ready)")
            return result

        cfg = self.cfg
        values = self.resolve_values()

        if ready1 and ready2:
            case = "C"
            changes = [(cfg["mode_key"], values["auto"])]
            if cfg.get("auto_switch_key") and cfg.get("auto_switch_on_value"):
                changes.append((cfg["auto_switch_key"],
                                cfg["auto_switch_on_value"]))
            mode_text, selected_text = "AUTO", "AUTOMATIC"
            extra = ["Automatic SIM Switching: ENABLED"]
        else:
            number = 1 if ready1 else 2
            case = "A" if number == 1 else "B"
            if not values["manual"]:
                print("[NOT SAVED] Could not find the manual-mode value on "
                      "the router.")
                for note in values["notes"]:
                    print("  ", note)
                print("   Set sim.mode_manual_value in "
                      "config/device_config.json.")
                result.update(case=case,
                              summary="NOT SAVED (manual value unknown)")
                return result
            if not values["sim_confirmed"]:
                print(f'[NOT SAVED] The router does not accept "'
                      f'{values["sim" + str(number)]}" as a SIM value.')
                result.update(case=case,
                              summary="NOT SAVED (SIM value unconfirmed)")
                return result
            changes = [(cfg["mode_key"], values["manual"]),
                       (cfg["selected_key"], values[f"sim{number}"])]
            mode_text, selected_text = "MANUAL", f"SIM {number}"
            extra = []

        result["case"] = case
        mirror = self._mirror_plan(changes[0][1])

        print("Planned changes:")
        for key, value in changes:
            print(f"  {key}: {self.uci_get(key)!r} -> {value!r}")
        if mirror:
            print(f"  {mirror['path']}: {mirror['old_raw'].strip()!r} -> "
                  f"{mirror['new_raw'].strip()!r}")

        if not self.config.get("auto_save_sim_config", True):
            print("[NOT SAVED] auto_save_sim_config is false.")
            result["summary"] = "NOT SAVED (auto save disabled)"
            return result

        ok, messages = self._write_and_verify(changes, mirror)
        for message in messages:
            print("[INFO]" if ok else "[ERROR]", message)

        if not ok:
            print("[FAIL] Configuration was not saved. Old values restored.")
            result["summary"] = "FAILED (old values restored)"
            return result

        self._persist(changes, mirror)
        result.update(ok=True, applied=True, mode=mode_text,
                      selected=selected_text,
                      summary=f"{mode_text} / {selected_text} saved")

        if mode_text == "MANUAL":
            print(f"Selected SIM: {selected_text}")
        print(f"SIM Mode: {mode_text}")
        for line in extra:
            print(line)
        print("Configuration Saved Successfully (read back and verified)")
        return result


class AutoImportantLogs(ImportantLogs):
    """Same log summary, without the interactive menu, plus a plain-English
    explanation built only from what modemwatch really logged."""

    def _menu(self, system_log, boot_log):
        lines = [l for l in system_log.splitlines()
                 if "modemwatch" in l.lower()]
        data = parse_modemwatch(lines)
        compute_labels(data, False)

        print("\n========================================")
        print("          WHAT THIS MEANS")
        print("========================================")

        if not lines:
            print("modemwatch has not written anything to the log yet "
                  "(common right after a reboot).")
            print("Run option 6 again in 1 to 2 minutes.")
            print("========================================")
            return

        current = data["current"]
        print("Active SIM       :", f"SIM {current}" if current
              else "not reported yet")
        print("Modem IMEI       :", data["imei"] or "not in the log yet")
        print()

        problems = 0
        for number in (1, 2):
            st = data["sims"][number]
            head = f"SIM {number}: "
            if st["inserted"] is None:
                print(head + "not reported yet. modemwatch only checks the "
                      "other SIM when it switches.")
            elif st["inserted"] is False:
                problems += 1
                print(head + "NO CARD FOUND (IMSI empty). Insert or re-seat "
                      "the SIM card in this slot.")
            elif st["ready"] is False:
                problems += 1
                print(head + "card found but modemwatch reported it NOT "
                      "READY.")
            else:
                text = head + "card found and READY"
                if st["carrier"]:
                    text += f" ({st['carrier']})"
                if st["registered"] is True:
                    text += ", connected to the mobile network."
                elif st["registered"] is False:
                    problems += 1
                    text += (", but NOT connected to the mobile network. "
                             "Possible causes: no coverage, wrong APN, or "
                             "an inactive plan.")
                else:
                    text += "."
                print(text)

        print()
        if problems:
            print(f"{problems} problem(s) found above. Everything else in "
                  "this report is informational.")
        else:
            print("No SIM problems found in the log.")
        print("(This comes from modemwatch's own log lines, router time "
              "is shown in the sections above.)")
        print("========================================")