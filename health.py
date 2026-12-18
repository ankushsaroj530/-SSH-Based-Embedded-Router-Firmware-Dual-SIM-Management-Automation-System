import os
import shlex
import time
from concurrent.futures import ThreadPoolExecutor

from modules.sim_manager import READY, UNKNOWN

PASS, FAIL, NA, INFO = "PASS", "FAIL", "NOT AVAILABLE", "INFO"

NET_SCRIPT = r'''
if ping -c 1 -W 3 8.8.8.8 >/dev/null 2>&1 </dev/null || ping -c 1 -W 3 1.1.1.1 >/dev/null 2>&1 </dev/null; then echo PING=ok; else echo PING=fail; fi
if nslookup google.com >/dev/null 2>&1 </dev/null; then echo DNS=ok; else echo DNS=fail; fi
echo LOAD=$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null)
'''


def _v(value):
    return value if value else NA


class HealthCheck:

    def __init__(self, ssh_manager, sim_manager, router_info, config):
        self.ssh = ssh_manager
        self.sim = sim_manager
        self.info = router_info
        self.config = config

    # ---------- parallel, read-only gathering over one SSH connection ----------
    def _net(self):
        status, out, err = self.ssh.execute_command(
            "sh -c " + shlex.quote(NET_SCRIPT), timeout=40)
        result = {}
        for line in out.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                result[key] = value.strip()
        return result

    def _ssh_ok(self):
        status, out, err = self.ssh.execute_command("echo ok", timeout=15)
        return status == 0 and "ok" in out

    @staticmethod
    def _safe(future, default):
        try:
            return future.result()
        except Exception:
            return default

    def gather(self):
        started = time.time()
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_ssh = pool.submit(self._ssh_ok)
            f_info = pool.submit(self.info.collect)
            f_sim = pool.submit(self.sim.detect, 0)
            f_net = pool.submit(self._net)
            bundle = {
                "ssh": self._safe(f_ssh, False),
                "info": self._safe(f_info, {"ok": False, "modem": {
                    "detected": False, "manufacturer": "", "model": "",
                    "status": NA}}),
                "sim": self._safe(f_sim, None),
                "net": self._safe(f_net, {}),
            }
        bundle["seconds"] = time.time() - started
        return bundle

    # ---------- evaluation ----------
    def evaluate(self, b):
        info, sim, net = b["info"], b["sim"], b["net"]
        checks = []

        def add(name, status, detail=""):
            checks.append({"name": name, "status": status, "detail": detail})

        add("SSH connectivity", PASS if b["ssh"] else FAIL)

        router_ok = bool(info.get("ok") and (info.get("model")
                                              or info.get("board")))
        add("Router status", PASS if router_ok else FAIL,
            f"{info.get('model') or NA}, uptime "
            f"{info.get('uptime_text', NA)}")

        modem = info.get("modem", {})
        add("Modem status", PASS if modem.get("detected") else FAIL,
            modem.get("status", NA))

        results = {
            "ssh": PASS if b["ssh"] else FAIL,
            "router": PASS if router_ok else FAIL,
            "modem": PASS if modem.get("detected") else FAIL,
        }

        if sim is None:
            add("SIM 1 / SIM 2", NA, "modemwatch log could not be read")
            results.update(sim_detection=NA, registration=NA)
        else:
            for number in (1, 2):
                st = sim["sims"][number]
                add(f"SIM {number}", INFO,
                    f"{st['detection']}, {st['readiness']}, "
                    f"{st['registration']}")

            inserted = [sim["sims"][n]["inserted"] for n in (1, 2)]
            if any(x is True for x in inserted):
                results["sim_detection"] = PASS
            elif all(x is False for x in inserted):
                results["sim_detection"] = FAIL
            else:
                results["sim_detection"] = NA

            current = sim["current"]
            add("Active SIM", PASS if current else NA,
                f"SIM {current}" if current else "")

            registered = (sim["sims"][current]["registered"]
                          if current in sim["sims"] else None)
            results["registration"] = (PASS if registered is True else
                                       FAIL if registered is False else NA)
            add("Network registration (active SIM)",
                results["registration"])

        wan_ok = bool(info.get("wan_ip") and info.get("defroute"))
        results["wan"] = PASS if wan_ok else FAIL
        add("WAN connectivity", results["wan"],
            f"{info.get('wan_dev') or NA} {info.get('wan_ip') or ''}".strip())

        internet = net.get("PING") == "ok"
        results["internet"] = PASS if internet else FAIL
        add("Internet connectivity", results["internet"],
            f"ping {'ok' if internet else 'failed'}, DNS "
            f"{net.get('DNS', NA)}")

        problems = self.sim.verify_saved()
        if problems is None:
            results["sim_config"] = NA
            add("Saved SIM configuration", NA,
                "nothing was saved by this tool yet")
        elif problems:
            results["sim_config"] = FAIL
            add("Saved SIM configuration", FAIL, "; ".join(problems))
        else:
            results["sim_config"] = PASS
            add("Saved SIM configuration", PASS,
                "values on the router match what was saved")

        required = ("ssh", "router", "modem", "sim_detection",
                    "sim_config", "registration", "wan")
        results["overall"] = PASS if all(
            results.get(k) == PASS for k in required) else FAIL
        return checks, results

    def run(self):
        print("\n========================================")
        print("     AUTOMATIC ROUTER HEALTH CHECK")
        print("========================================")
        print("Running checks in parallel (read-only, no reboot)...")

        bundle = self.gather()
        checks, results = self.evaluate(bundle)

        print()
        for check in checks:
            line = f"[{check['status']}] {check['name']}"
            if check["detail"]:
                line += " - " + check["detail"]
            print(line)

        print(f"\nChecks finished in {bundle['seconds']:.1f}s")
        print("Overall:", results["overall"])
        print("========================================")
        return bundle, checks, results

    # ---------- final report ----------
    def final_report(self, fw, hostname, reports_dir, at_cache):
        bundle = self.gather()
        checks, results = self.evaluate(bundle)
        info, sim, net = bundle["info"], bundle["sim"], bundle["net"]
        modem = info.get("modem", {})
        sims = sim["sims"] if sim else {}

        def sim_rows(number):
            st = sims.get(number)
            if not st:
                return [NA, NA, NA, NA]
            return [st["detection"], st["readiness"], st["registration"],
                    _v(st["carrier"])]

        mode_value = info.get("mode_value", "")
        selected_value = info.get("selected_value", "")
        cfg = self.sim.cfg
        if not mode_value:
            sim_mode, selected = NA, NA
        elif mode_value.lower() == "auto":
            sim_mode, selected = "AUTO", "AUTOMATIC"
        else:
            sim_mode = "MANUAL"
            if selected_value == cfg.get("sim1_value"):
                selected = "SIM1"
            elif selected_value == cfg.get("sim2_value"):
                selected = "SIM2"
            else:
                selected = selected_value or NA

        wan_status = (f"UP ({info['wan_ip']} on {info['wan_dev']})"
                      if results["wan"] == PASS else "DOWN")
        internet = ("CONNECTED" if results["internet"] == PASS
                    else "NOT CONNECTED")

        s1, s2 = sim_rows(1), sim_rows(2)
        imei = (sim or {}).get("imei") or at_cache.get("imei")

        lines = [
            "========================================",
            "       FINAL ROUTER TEST REPORT",
            "========================================",
            "",
            "ROUTER INFORMATION",
            f"Router Model: {_v(info.get('model'))}",
            f"Hardware Version: {_v(info.get('hw_version'))}",
            f"Firmware Version: {_v(info.get('os'))}",
            f"Operating System: {_v(info.get('os'))}",
            f"Architecture: {_v(info.get('arch'))}",
            f"Router IP: {hostname}",
            f"LAN IP: {_v(info.get('lan_ip'))}",
            f"WAN IP: {_v(info.get('wan_ip'))}",
            f"WAN MAC: {_v(info.get('wan_mac'))}",
            f"Uptime: {info.get('uptime_text', NA)}",
            "",
            "MODEM INFORMATION",
            f"Manufacturer: {_v(modem.get('manufacturer'))}",
            f"Model: {_v(modem.get('model'))}",
            f"IMEI: {_v(imei)}",
            f"Modem Firmware: {_v(at_cache.get('firmware'))}",
            f"Modem Status: {_v(modem.get('status'))}",
            "",
            "SIM INFORMATION",
            f"SIM1 Detection: {s1[0]}",
            f"SIM1 Readiness: {s1[1]}",
            f"SIM1 Registration: {s1[2]}",
            f"SIM1 Operator: {s1[3]}",
            "",
            f"SIM2 Detection: {s2[0]}",
            f"SIM2 Readiness: {s2[1]}",
            f"SIM2 Registration: {s2[2]}",
            f"SIM2 Operator: {s2[3]}",
            "",
            "SIM Configuration:",
            sim_mode,
            "",
            "Selected SIM:",
            selected,
            "",
            "NETWORK STATUS",
            f"WAN Status: {wan_status}",
            f"Internet Connectivity: {internet}",
            f"Signal Strength: {_v(at_cache.get('signal'))}",
            f"Network Type: {_v(at_cache.get('network_type'))}",
            "",
            "FIRMWARE STATUS",
            f"Firmware Filename: {fw.get('filename', NA)}",
            f"SHA-256: {fw.get('sha256', NA)}",
            f"Compatibility: {fw.get('compat', NA)}",
            f"Upload Status: {fw.get('upload', NA)}",
            f"Flash Status: {fw.get('flash', NA)}",
            f"Configuration Retention: {fw.get('retention', NA)}",
            f"Post-Flash Verification: {fw.get('verify', NA)}",
            "",
            "FINAL TEST RESULTS",
            f"SSH Connection: {results['ssh']}",
            f"Router Detection: {results['router']}",
            f"Modem Detection: {results['modem']}",
            f"SIM Detection: {results['sim_detection']}",
            f"SIM Configuration: {results['sim_config']}",
            f"Network Registration: {results['registration']}",
            f"WAN Connectivity: {results['wan']}",
            "",
            f"Overall Result: {results['overall']}",
            "(PASS only if all seven final test results are PASS)",
            "========================================",
        ]
        text = "\n".join(lines)
        print("\n" + text)

        os.makedirs(reports_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        safe_host = hostname.replace(":", "_").replace("/", "_")
        path = os.path.join(reports_dir,
                            f"final_report_{safe_host}_{stamp}.txt")
        with open(path, "w", encoding="utf-8") as file:
            file.write(text + "\n")
        print("\n[SUCCESS] Report saved:", path)
        return results