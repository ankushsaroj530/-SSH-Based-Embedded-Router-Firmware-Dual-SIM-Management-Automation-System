import os
import shlex
import time

SFTP_CHECK = (
    "for f in /usr/libexec/sftp-server /usr/lib/sftp-server "
    "/usr/lib/openssh/sftp-server /usr/libexec/openssh/sftp-server; do "
    "[ -x \"$f\" ] && echo yes && break; done"
)


class FileTransfer:
    """Transfers files over the existing paramiko SSH session.

    Uses SFTP only if the router has an SFTP server, otherwise streams
    the file with 'cat'. No scp.exe, no known_hosts, no second password.
    """

    CHUNK = 256 * 1024
    WINDOW = 8 * 1024 * 1024

    def __init__(self, ssh_manager):
        self.ssh = ssh_manager
        self._sftp_available = None
        self._last_print = 0.0
        self._last_pct = -1

    def _transport(self):
        if not self.ssh.ensure_connected():
            raise RuntimeError("SSH not connected")
        return self.ssh.client.get_transport()

    def _has_sftp_server(self):
        if self._sftp_available is None:
            status, out, err = self.ssh.execute_command(SFTP_CHECK, timeout=10)
            self._sftp_available = "yes" in out
        return self._sftp_available

    def _reset_progress(self):
        self._last_print = 0.0
        self._last_pct = -1

    def _progress(self, done, total):
        """Prints at most about 5 times per second."""
        if not total:
            return
        now = time.time()
        pct = done * 100 // total
        if pct == self._last_pct:
            return
        if pct < 100 and now - self._last_print < 0.2:
            return
        self._last_pct = pct
        self._last_print = now
        print(f"\r  {pct}% ({done}/{total} bytes)", end="", flush=True)

    # ---------------- upload ----------------
    def _upload_sftp(self, local_path, remote_path):
        self._transport()
        sftp = self.ssh.client.open_sftp()
        try:
            sftp.get_channel().settimeout(120)
            sftp.put(local_path, remote_path, callback=self._progress,
                     confirm=False)
        finally:
            sftp.close()
        print()

    def _upload_stream(self, local_path, remote_path):
        total = os.path.getsize(local_path)
        channel = self._transport().open_session(window_size=self.WINDOW)
        channel.settimeout(120)

        try:
            channel.exec_command("cat > " + shlex.quote(remote_path))

            sent = 0
            with open(local_path, "rb") as file:
                while True:
                    chunk = file.read(self.CHUNK)
                    if not chunk:
                        break
                    channel.sendall(chunk)
                    sent += len(chunk)
                    self._progress(sent, total)

            channel.shutdown_write()
            status = channel.recv_exit_status()
        finally:
            channel.close()

        print()

        if status != 0:
            raise RuntimeError(
                "Remote write failed, exit status " + str(status)
            )

    def upload_file(self, local_path, remote_path):
        if not os.path.isfile(local_path):
            print("[ERROR] Local file not found")
            return False

        print("\nUploading:", os.path.basename(local_path))
        print("Destination:", remote_path)
        self._reset_progress()
        started = time.time()

        try:
            if not self.ssh.ensure_connected():
                print("[FAIL] File upload failed: SSH not connected")
                return False

            if self._has_sftp_server():
                try:
                    self._upload_sftp(local_path, remote_path)
                except Exception as sftp_error:
                    print("\n[INFO] SFTP failed, using stream upload:",
                          sftp_error)
                    self._reset_progress()
                    self._upload_stream(local_path, remote_path)
            else:
                self._upload_stream(local_path, remote_path)

            seconds = max(time.time() - started, 0.1)
            speed = os.path.getsize(local_path) / 1024 / seconds
            print(f"[SUCCESS] File uploaded in {seconds:.0f}s "
                  f"({speed:.0f} KB/s)")
            return True

        except Exception as error:
            print("[FAIL] File upload failed:", error)
            return False

    # ---------------- download ----------------
    def _download_sftp(self, remote_path, local_path):
        self._transport()
        sftp = self.ssh.client.open_sftp()
        try:
            sftp.get(remote_path, local_path, callback=self._progress)
        finally:
            sftp.close()
        print()

    def _download_stream(self, remote_path, local_path):
        channel = self._transport().open_session(window_size=self.WINDOW)

        try:
            channel.exec_command("cat " + shlex.quote(remote_path))

            with open(local_path, "wb") as file:
                while True:
                    data = channel.recv(self.CHUNK)
                    if not data:
                        break
                    file.write(data)

            status = channel.recv_exit_status()
        finally:
            channel.close()

        if status != 0:
            raise RuntimeError(
                "Remote read failed, exit status " + str(status)
            )

    def download_file(self, remote_path, local_path):
        os.makedirs(
            os.path.dirname(os.path.abspath(local_path)),
            exist_ok=True
        )

        print("\nDownloading:", remote_path)
        self._reset_progress()

        try:
            if not self.ssh.ensure_connected():
                print("[FAIL] File download failed: SSH not connected")
                return False

            if self._has_sftp_server():
                try:
                    self._download_sftp(remote_path, local_path)
                except Exception as sftp_error:
                    print("\n[INFO] SFTP failed, using stream download:",
                          sftp_error)
                    self._download_stream(remote_path, local_path)
            else:
                self._download_stream(remote_path, local_path)

            print("[SUCCESS] File downloaded to", local_path)
            return True

        except Exception as error:
            print("[FAIL] File download failed:", error)
            return False