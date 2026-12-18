import shlex
import time

import paramiko


class SSHManager:

    def __init__(self):
        self.client = None
        self._creds = None

    @staticmethod
    def quote(value):
        return shlex.quote(value)

    def _drop(self):
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None

    def connect(self, hostname, username, password, port=22, quiet=False):
        self._drop()

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        try:
            client.connect(
                hostname=hostname,
                port=port,
                username=username,
                password=password,
                timeout=10,
                banner_timeout=15,
                auth_timeout=15,
                allow_agent=False,
                look_for_keys=False,
            )

            transport = client.get_transport()
            if transport:
                transport.set_keepalive(15)

            self.client = client
            self._creds = (hostname, username, password, port)
            if not quiet:
                print("[SUCCESS] SSH Connected")
            return True

        except paramiko.AuthenticationException:
            if not quiet:
                print("[ERROR] Authentication failed "
                      "(wrong username/password)")
        except Exception as error:
            if not quiet:
                print("[ERROR] SSH Connection Failed:", error)

        client.close()
        return False

    def is_connected(self):
        if not self.client:
            return False
        transport = self.client.get_transport()
        return bool(transport and transport.is_active())

    def ensure_connected(self):
        """Reconnects with the saved login if the session was lost."""
        if self.is_connected():
            return True
        if not self._creds:
            return False

        print("[WARN] SSH session lost, reconnecting...")
        hostname, username, password, port = self._creds
        return self.connect(hostname, username, password, port)

    def reconnect(self, attempts=30, delay=3):
        """Silent retry loop, used after the router reboots."""
        if not self._creds:
            return False
        hostname, username, password, port = self._creds
        for _ in range(attempts):
            if self.connect(hostname, username, password, port, quiet=True):
                return True
            time.sleep(delay)
        return False

    def execute_command(self, command, timeout=120):
        """Returns (exit_status, stdout, stderr)."""
        if not self.ensure_connected():
            return 1, "", "SSH not connected"

        try:
            stdin, stdout, stderr = self.client.exec_command(
                command, timeout=timeout
            )
            output = stdout.read().decode("utf-8", errors="replace")
            error = stderr.read().decode("utf-8", errors="replace")
            status = stdout.channel.recv_exit_status()
            return status, output, error

        except Exception as error:
            return 1, "", str(error)

    def make_directory(self, remote_directory):
        return self.execute_command("mkdir -p " + self.quote(remote_directory))

    def close(self):
        if self.client:
            try:
                self.client.close()
                print("[INFO] SSH Disconnected")
            except Exception:
                pass
            self.client = None