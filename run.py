import os
import json
import time
import inspect
import getpass
import threading
import posixpath

from modules.ssh_manager import SSHManager
from modules.connectivity import check_connectivity
from modules.file_transfer import FileTransfer
from modules.remote_commands import RemoteCommands
from modules.device_monitor import DeviceMonitor
from modules.firmware_manager import FirmwareManager
from modules.reboot_manager import RebootManager
from modules.report_generator import ReportGenerator
from modules.sim_manager import SimManager
from modules.router_info import RouterInfo
from modules.live_logs import LiveLogs


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config", "device_config.json")
FIRMWARE_DIR = os.path.join(BASE_DIR, "firmware")

DEFAULT_CONFIG = {
    "hostname": "192.168.1.1",
    "port": 22,
    "username": "root",
    "remote_firmware_directory": "/tmp",
    "reboot_timeout": 300,
    "keep_settings": True,
    "skip_upload_if_same_size": True,
    "automation": {
        "enabled": True,
        "live_logs": False,
        "firmware_file": "",
    },
    "sim": {
        "mode_key": "modemwatch.settings.auto_switch",
        "mode_auto_value": "Auto",
        "mode_manual_value": "Manual",
        "selected_key": "modemwatch.settings.sim_switch",
        "sim1_value": "1",
        "sim2_value": "2",
        "auto_switch_key": "",
        "auto_switch_on_value": "",
        "apply_command": "",
        "require_registration": False,
        "verify_values": True,
        "detect_wait_seconds": 120,
    },
}


def params(function):
    return list(inspect.signature(function).parameters)


def check_files():
    """Stops early if a module file is an old version."""
    problems = []

    if not hasattr(SSHManager, "reconnect"):
        problems.append("modules/ssh_manager.py")

    if not hasattr(FirmwareManager, "ensure_on_router"):
        problems.append("modules/firmware_manager.py")

    if "down_timeout" not in params(RebootManager.wait_for_device):
        problems.append("modules/reboot_manager.py")

    if params(SimManager.__init__) != ["self", "ssh_manager", "config"] \
            or not hasattr(SimManager, "detect"):
        problems.append("modules/sim_manager.py")

    if params(RouterInfo.__init__) != \
            ["self", "ssh_manager", "sim_manager", "hostname"]:
        problems.append("modules/router_info.py")

    if params(LiveLogs.__init__) != \
            ["self", "ssh_manager", "sim_manager", "router_info"]:
        problems.append("modules/live_logs.py")

    if problems:
        print("[ERROR] These files are an OLD version. Replace them with "
              "the versions from my earlier message:")
        for name in problems:
            print("   ", name)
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


def save_config(config):
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as file:
        json.dump(config, file, indent=4)
    print("[SUCCESS] Settings saved to", CONFIG_FILE)


def ask(prompt, default):
    value = input(f"{prompt} [{default}]: ").strip()
    return value if value else str(default)


def clean_name(value):
    """Drops quotes and folders, e.g. 'file.bin"' -> 'file.bin'."""
    return os.path.basename(value.strip().strip("\"' "))


def fmt(seconds):
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m {secs:02d}s"


def default_firmware_name(config):
    name = config["automation"].get("firmware_file", "").strip()
    if name:
        return clean_name(name)

    if not os.path.isdir(FIRMWARE_DIR):
        return ""

    files = [
        f for f in os.listdir(FIRMWARE_DIR)
        if os.path.isfile(os.path.join(FIRMWARE_DIR, f))
        and not f.startswith(".")
    ]
    return files[0] if len(files) == 1 else ""


def flash_flow(ctx):
    """Option 7: SIM config + upload (parallel), then flash, then logs."""
    config = ctx["config"]
    ssh = ctx["ssh"]
    sim = ctx["sim"]
    info = ctx["info"]
    firmware = ctx["firmware"]
    reboot = ctx["reboot"]
    state = ctx["state"]

    default_name = default_firmware_name(config)
    if default_name:
        name = ask("Firmware filename", default_name)
    else:
        name = input("Firmware filename: ").strip()

    filename = clean_name(name)
    if not filename:
        print("[ERROR] Firmware filename is required")
        return

    local_path = os.path.join(FIRMWARE_DIR, filename)
    remote_path = posixpath.join(config["remote_firmware_directory"], filename)
    have_local = os.path.isfile(local_path)

    if not have_local and not firmware.remote_size(remote_path):
        print("[ERROR] Firmware not found locally in:", FIRMWARE_DIR)
        print("        and not on the router at:", remote_path)
        state["update"] = "FAIL"
        return

    keep = config.get("keep_settings", True)

    print("\n========================================")
    print("   SIM CONFIG + UPLOAD + FLASH")
    print("========================================")
    print("1. Detect SIM 1 / SIM 2 and save the SIM configuration")
    print("   (runs at the same time as the upload)")
    print("2. Upload firmware (skipped if already on the router)")
    print("3. Flash permanently. Settings will be",
          "KEPT" if keep else "WIPED")
    print("4. Reconnect, check the saved settings, start live logs")
    print("\nDo not power off the router until it is back online.")

    if input("Type FLASH to start: ").strip() != "FLASH":
        print("[INFO] Cancelled")
        return

    t_start = time.time()

    # ---- Phase 1: SIM configuration in the background, upload here
    result = {}

    def sim_job():
        try:
            result["sim"] = sim.run_auto_config()
        except Exception as error:
            result["error"] = str(error)

    worker = threading.Thread(target=sim_job, daemon=True)
    worker.start()

    t1 = time.time()
    if have_local:
        upload_ok, _ = firmware.ensure_on_router(
            local_path, remote_path,
            skip_if_same=config.get("skip_upload_if_same_size", True),
        )
    else:
        print("[INFO] Using the file already on the router "
              "(no local copy to compare)")
        upload_ok = True
    t_upload = time.time() - t1

    if worker.is_alive():
        print("[WAIT] Waiting for the SIM check to finish...")
    worker.join()
    t_phase1 = time.time() - t1

    if "sim" in result:
        sim.print_report(result["sim"], info)
    else:
        print("[ERROR] SIM step failed:", result.get("error", "unknown"))

    print(f"[TIME] Upload {fmt(t_upload)}, SIM step plus upload "
          f"together {fmt(t_phase1)}")

    if not upload_ok:
        state["upload"] = "FAIL"
        state["verify"] = "FAIL"
        state["update"] = "FAIL"
        print("[STOP] Upload failed, nothing was flashed.")
        return

    state["upload"] = "PASS"
    state["verify"] = "PASS"

    # ---- Phase 2: flash
    if not firmware.execute_update(remote_path, keep):
        state["update"] = "FAIL"
        return

    t2 = time.time()
    came_back = reboot.wait_for_device(
        ctx["hostname"], ctx["port"], config["reboot_timeout"]
    )

    if not reboot.went_down:
        print("[FAIL] The router never rebooted, so the firmware was NOT "
              "flashed.")
        _, out, err = ssh.execute_command(
            "cat /tmp/sysupgrade.log 2>/dev/null", timeout=15
        )
        if out.strip() or err.strip():
            print("Router flash log:")
            print((out or err).strip())
        state["update"] = "FAIL"
        return

    if not came_back:
        state["update"] = "FAIL"
        return

    # ---- Phase 3: reconnect and check
    if not ssh.reconnect(attempts=30, delay=3):
        print("[INFO] Router is up but SSH login failed. "
              "Restart the program.")
        state["update"] = "PASS"
        return

    print("[PASS] Reconnected after flash")
    state["update"] = "PASS"
    print(f"[TIME] Flash and reboot {fmt(time.time() - t2)}")

    print("Firmware now on router:", info.firmware_version())

    problems = sim.verify_saved()
    if problems is None:
        print("[INFO] No SIM settings were saved before the flash.")
    elif problems:
        print("[WARN] Some SIM settings did NOT survive the flash:")
        for problem in problems:
            print("   ", problem)
        print("       Run option 14 to save them again.")
    else:
        print("[PASS] SIM settings were kept after the flash:")
        for key, value in sim.last_applied:
            print(f"   {key} = {value}")

    print(f"\n[TIME] Total {fmt(time.time() - t_start)}")
    print("[INFO] Starting live logs (Ctrl+C returns to the menu)")
    ctx["logs"].run(auto=True)


def run_health_check(ctx):
    """Option 16: everything that needs no input. Never flashes."""
    config = ctx["config"]
    ssh = ctx["ssh"]
    state = ctx["state"]
    sim = ctx["sim"]
    info = ctx["info"]

    print("\n========================================")
    print("   AUTOMATIC DEVICE HEALTH CHECK")
    print("========================================")

    total = 7

    def step(number, title, function):
        print(f"\n[AUTO {number}/{total}] {title}")
        try:
            function()
        except KeyboardInterrupt:
            raise
        except Exception as error:
            print(f"[ERROR] Step failed: {error}")

    def ssh_status():
        print("[PASS] SSH Connected" if ssh.ensure_connected()
              else "[FAIL] SSH not connected")

    def sim_step():
        report = sim.run_auto_config(wait=30)
        sim.print_report(report, info)

    def firmware_step():
        name = default_firmware_name(config)
        if not name:
            print("[SKIP] No firmware name configured.")
            return
        path = posixpath.join(config["remote_firmware_directory"], name)
        size = ctx["firmware"].remote_size(path)
        if size:
            print(f"[PASS] {name} is on the router ({size} bytes)")
        else:
            print(f"[INFO] {name} is not on the router yet "
                  "(option 7 uploads it)")

    def report_step():
        ctx["reports"].generate_report(
            ctx["hostname"], "Firmware update",
            state["upload"], state["verify"], state["update"],
        )

    step(1, "SSH connection status", ssh_status)
    step(2, "Device connectivity",
         lambda: check_connectivity(ctx["hostname"], ctx["port"]))
    step(3, "CPU, RAM and storage", ctx["monitor"].show_monitor)
    step(4, "SIM detection and configuration", sim_step)
    step(5, "Router information", info.show)
    step(6, "Firmware on router", firmware_step)
    step(7, "Report", report_step)

    if config["automation"].get("live_logs", False):
        print("\n[AUTO] Live router logs (Ctrl+C to stop)")
        ctx["logs"].run(auto=True)


def print_menu():
    print("\n========================================")
    print("       MAIN MANAGEMENT MENU")
    print("========================================")
    print("1. SSH Connection Status")
    print("2. Check Device Connectivity")
    print("3. Upload Firmware")
    print("4. Download File")
    print("5. Execute Remote Linux Command")
    print("6. Monitor CPU, RAM and Storage")
    print("7. Execute Firmware Update  (SIM config + upload + flash)")
    print("8. Reboot Linux Device")
    print("9. Generate Firmware Report")
    print("10. Disconnect")
    print("11. Live Router Logs")
    print("12. Router and Modem Information")
    print("13. Detect SIM Cards")
    print("14. Automatic SIM Configuration")
    print("15. SIM Configuration Setup")
    print("16. Automatic Device Health Check")
    print("0. Exit")


def main():
    print("VERSION 5 (16-option menu, fast flash)")

    if not check_files():
        return

    config = load_config()

    print("\n========================================")
    print("   SSH FIRMWARE MANAGEMENT SYSTEM")
    print("========================================")

    hostname = ask("Device IP", config["hostname"])
    try:
        port = int(ask("SSH port", config["port"]))
    except ValueError:
        print("[ERROR] Invalid port")
        return
    username = ask("Username", config["username"])

    print("\nDevice IP:", hostname)
    print("Username:", username)

    ping_status, ssh_status = check_connectivity(hostname, port)

    if not ssh_status:
        print("\n[ERROR] SSH service is unavailable")
        return

    password = getpass.getpass("\nEnter device password: ")

    ssh = SSHManager()

    if not ssh.connect(hostname, username, password, port):
        return

    transfer = FileTransfer(ssh)
    remote = RemoteCommands(ssh)
    monitor = DeviceMonitor(ssh)
    firmware = FirmwareManager(ssh, transfer)
    reboot = RebootManager(ssh)
    reports = ReportGenerator(os.path.join(BASE_DIR, "reports"))

    sim = SimManager(ssh, config)
    info = RouterInfo(ssh, sim, hostname)
    logs = LiveLogs(ssh, sim, info)

    state = {
        "upload": "NOT PERFORMED",
        "verify": "NOT PERFORMED",
        "update": "NOT PERFORMED",
    }

    ctx = {
        "config": config, "ssh": ssh, "state": state,
        "hostname": hostname, "port": port,
        "transfer": transfer, "monitor": monitor, "sim": sim,
        "info": info, "firmware": firmware, "reports": reports,
        "logs": logs, "reboot": reboot,
    }

    try:
        if config["automation"].get("enabled", True):
            try:
                run_health_check(ctx)
            except KeyboardInterrupt:
                print("\n[INFO] Automatic health check stopped")

        while True:
            print_menu()
            choice = input("\nEnter your choice: ").strip()

            if choice == "1":
                print("[PASS] SSH Connected" if ssh.ensure_connected()
                      else "[FAIL] SSH not connected")

            elif choice == "2":
                check_connectivity(hostname, port)

            elif choice == "3":
                filename = clean_name(input("Enter firmware filename: "))
                local_path = os.path.join(FIRMWARE_DIR, filename)
                if not filename or not os.path.isfile(local_path):
                    print("[ERROR] Firmware file not found in:", FIRMWARE_DIR)
                    continue
                remote_path = posixpath.join(
                    config["remote_firmware_directory"], filename
                )
                ok = firmware.upload_firmware(local_path, remote_path)
                state["upload"] = "PASS" if ok else "FAIL"
                state["verify"] = "PASS" if ok else "FAIL"

            elif choice == "4":
                remote_path = input("Enter remote file path: ").strip()
                filename = clean_name(
                    input("Enter local download filename: ")
                )
                if not remote_path or not filename:
                    print("[ERROR] Path and filename are required")
                    continue
                transfer.download_file(
                    remote_path, os.path.join(FIRMWARE_DIR, filename)
                )

            elif choice == "5":
                command = input("Enter Linux command: ").strip()
                if command:
                    remote.execute(command)

            elif choice == "6":
                monitor.show_monitor()

            elif choice == "7":
                try:
                    flash_flow(ctx)
                except KeyboardInterrupt:
                    print("\n[INFO] Stopped")

            elif choice == "8":
                if reboot.reboot():
                    if reboot.wait_for_device(
                        hostname, port, config["reboot_timeout"]
                    ):
                        if ssh.reconnect(attempts=30, delay=3):
                            print("[PASS] Reconnected")
                        else:
                            print("[INFO] Restart the program to reconnect")
                            break

            elif choice == "9":
                reports.generate_report(
                    hostname, "Firmware update",
                    state["upload"], state["verify"], state["update"],
                )

            elif choice == "10":
                ssh.close()
                return

            elif choice == "11":
                logs.run()

            elif choice == "12":
                info.show()

            elif choice == "13":
                data = sim.detect(
                    wait=int(config["sim"].get("detect_wait_seconds", 120))
                )
                sim.print_report({"data": data, "lines": []}, info)

            elif choice == "14":
                report = sim.run_auto_config()
                sim.print_report(report, info)

            elif choice == "15":
                if sim.setup():
                    save_config(config)
                else:
                    print("[INFO] No changes made")

            elif choice == "16":
                try:
                    run_health_check(ctx)
                except KeyboardInterrupt:
                    print("\n[INFO] Automatic health check stopped")

            elif choice == "0":
                print("[INFO] Exiting application")
                break

            else:
                print("[ERROR] Invalid choice")

    except KeyboardInterrupt:
        print("\n[INFO] Application interrupted")

    except Exception as error:
        print("[ERROR] Application:", error)

    finally:
        ssh.close()


if __name__ == "__main__":
    main()