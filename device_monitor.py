class DeviceMonitor:

    def __init__(self, ssh_manager):
        self.ssh = ssh_manager

    def _run(self, title, command):
        print(f"\n--- {title} ---")
        status, output, error = self.ssh.execute_command(command, timeout=30)
        text = output.strip() or error.strip()
        print(text if text else "(no data)")

    def show_monitor(self):
        print("\n========================================")
        print("          DEVICE MONITOR")
        print("========================================")

        self._run("Uptime / Load", "uptime")
        self._run("CPU", "top -bn1 | head -n 5")
        self._run("Memory", "free")
        self._run("Storage", "df -h")