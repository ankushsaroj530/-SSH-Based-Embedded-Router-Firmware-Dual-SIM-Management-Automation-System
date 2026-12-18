import socket
import time


class RebootManager:

    def __init__(self, ssh_manager):
        self.ssh = ssh_manager
        self.went_down = False
        self.down_seconds = 0.0
        self.up_seconds = 0.0

    def reboot(self):
        answer = input("Reboot the device now? (yes/no): ").strip().lower()

        if answer not in ("yes", "y"):
            print("[INFO] Reboot cancelled")
            return False

        print("[INFO] Sending reboot command...")

        # The connection drops while rebooting, so errors here are expected
        self.ssh.execute_command("reboot", timeout=10)
        return True

    @staticmethod
    def _port_open(hostname, port, timeout=0.5):
        try:
            with socket.create_connection((hostname, int(port)),
                                          timeout=timeout):
                return True
        except OSError:
            return False

    def wait_down(self, hostname, port, down_timeout=90):
        """True once the router stops answering (it started writing)."""
        self.went_down = False

        print(f"[INFO] Waiting for the router to start writing the "
              f"firmware (up to {down_timeout}s)...")
        t0 = time.time()
        last_note = 0
        while time.time() - t0 < down_timeout:
            if not self._port_open(hostname, port):
                self.went_down = True
                break
            elapsed = int(time.time() - t0)
            if elapsed - last_note >= 15:
                last_note = elapsed
                print(f"[INFO] Router still up... {elapsed}s")
            time.sleep(1.0)
        self.down_seconds = time.time() - t0

        if not self.went_down:
            print(f"[FAIL] The router stayed online for {down_timeout}s, "
                  "so it did not reboot.")
        return self.went_down

    def wait_up(self, hostname, port, timeout=420):
        print("[INFO] Router is writing the firmware and rebooting. "
              "Waiting for it to come back...")
        t1 = time.time()
        last_note = 0
        while time.time() - t1 < timeout:
            if self._port_open(hostname, port):
                self.up_seconds = time.time() - t1
                print(f"[PASS] Router is back online "
                      f"({int(self.up_seconds)}s)")
                return True
            elapsed = int(time.time() - t1)
            if elapsed - last_note >= 30:
                last_note = elapsed
                print(f"[INFO] Still waiting... {elapsed}s")
            time.sleep(0.5)

        print("[FAIL] Router did not come back within", timeout, "seconds")
        return False

    def wait_for_device(self, hostname, port, timeout=420, down_timeout=90):
        """True only if the router went offline AND came back."""
        if not self.wait_down(hostname, port, down_timeout):
            return False
        return self.wait_up(hostname, port, timeout)