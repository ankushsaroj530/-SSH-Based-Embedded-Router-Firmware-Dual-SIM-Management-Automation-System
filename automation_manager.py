
import os
from datetime import datetime

from modules.connectivity import check_connectivity


class AutomationManager:
    """Read-only router and modem health check."""

    def __init__(
        self, ssh_manager, modem_manager, sim_manager,
        router_info, hostname, port, report_directory
    ):
        self.ssh = ssh_manager
        self.modem = modem_manager
        self.sim = sim_manager
        self.info = router_info
        self.hostname = hostname
        self.port = int(port)
        self.report_directory = report_directory

    def _read(self, title, command, lines=None):
        status, output, error = self.ssh.execute_command(
            command, timeout=30
        )

        value = output.strip() or error.strip() or "No data returned"

        if lines:
            value = "\n".join(value.splitlines()[:lines])

        print(f"\n--- {title} ---")
        print(value)

        return value, status == 0

    def run_health_check(self):
        print("\n========================================")
        print("       AUTOMATIC DEVICE HEALTH CHECK")
        print("========================================")
        print("READ-ONLY CHECK")
        print("No SIM switching or router configuration changes")

        report = [
            "========================================",
            " AUTOMATIC DEVICE HEALTH CHECK REPORT",
            "========================================",
            f"Date/time : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"Router IP : {self.hostname}",
            "Mode      : READ-ONLY",
            ""
        ]

        ping_ok, ssh_ok = check_connectivity(
            self.hostname, self.port
        )

        report += [
            f"Ping     : {'PASS' if ping_ok else 'WARN/FAIL'}",
            f"SSH port : {'PASS' if ssh_ok else 'FAIL'}"
        ]

        # Router information
        model = self.info.router_model()
        firmware = self.info.firmware_version()
        lan_ip = self.info.lan_ip()
        wan_device, wan_mac = self.info.wan_interface_and_mac()

        print("\n--- Router Information ---")
        print("Model         :", model)
        print("Firmware      :", firmware)
        print("LAN IP        :", lan_ip)
        print("WAN interface :", wan_device or "Not available")
        print("WAN MAC       :", wan_mac or "Not available")

        report += [
            f"Router model : {model}",
            f"Firmware     : {firmware}",
            f"LAN IP       : {lan_ip}",
            f"WAN device   : {wan_device or 'Not available'}",
            f"WAN MAC      : {wan_mac or 'Not available'}"
        ]

        # System monitoring
        uptime, _ = self._read("Uptime / Load", "uptime")
        cpu, _ = self._read(
            "CPU Snapshot", "top -bn1 | head -n 5", 5
        )
        memory, _ = self._read("Memory", "free")
        storage, _ = self._read("Storage", "df -h")

        report += [
            "",
            "--- Uptime / Load ---",
            uptime,
            "",
            "--- CPU ---",
            cpu,
            "",
            "--- Memory ---",
            memory,
            "",
            "--- Storage ---",
            storage
        ]

        # Modem and SIM information
        print("\n--- Modem / Active SIM ---")

        at_port = self.modem.find_at_port()

        if not at_port:
            print("No modem AT port responded")

            report += [
                "",
                "Modem AT port : NOT FOUND",
                "SIM status    : UNKNOWN"
            ]

        else:
            modem_model = self.modem.identify() or "Not available"
            active_sim = self.sim.get_active_sim()
            live = self.sim._read_status()

            sim_label = self.sim.label(live)
            registration = (
                (live or {}).get("registration") or "Unknown"
            )
            operator = (
                (live or {}).get("operator") or "Not available"
            )
            signal = (
                (live or {}).get("signal") or "Not available"
            )
            reason = (live or {}).get("reason") or ""

            print("AT port       :", at_port)
            print("Modem model   :", modem_model)
            print(
                "Active SIM    :",
                f"SIM {active_sim}" if active_sim else "Unknown"
            )
            print("SIM status    :", sim_label)
            print("Registration  :", registration)
            print("Operator      :", operator)
            print("Signal        :", signal)

            if reason:
                print("Status detail :", reason)

            report += [
                "",
                f"Modem AT port : {at_port}",
                f"Modem model   : {modem_model}",
                f"Active SIM    : {('SIM ' + str(active_sim)) if active_sim else 'Unknown'}",
                f"SIM status    : {sim_label}",
                f"Registration  : {registration}",
                f"Operator      : {operator}",
                f"Signal        : {signal}"
            ]

            if reason:
                report.append(f"SIM detail    : {reason}")

        report += [
            "",
            "No SIM switch was performed.",
            "No UCI/router settings were changed.",
            "No firmware was uploaded or flashed.",
            "========================================"
        ]

        # Save report
        os.makedirs(self.report_directory, exist_ok=True)

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_host = self.hostname.replace(":", "_").replace("/", "_")

        path = os.path.join(
            self.report_directory,
            f"health_check_{safe_host}_{stamp}.txt"
        )

        with open(path, "w", encoding="utf-8") as file:
            file.write("\n".join(report) + "\n")

        print("\n========================================")
        print("[SUCCESS] Health check completed")
        print("[SUCCESS] Report saved:", path)
        print("[INFO] No router settings or firmware changed")
        print("========================================")

        return path
