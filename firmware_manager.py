
import hashlib
import os
import shlex

FLASH_VERSION = 4

PREFLIGHT = r"""
FILE="$1"
DIR="$2"
mkdir -p "$DIR" 2>/dev/null
p() { printf '%s=%s\n' "$1" "$2"; }
p OPENWRT "$([ -r /etc/openwrt_release ] && echo 1)"
p SYSUPGRADE "$(command -v sysupgrade)"
p TMPFREE "$(df -k "$DIR" 2>/dev/null | tail -n 1 | awk '{print $4}')"
p MEMFREE "$(awk '/^MemAvailable/{a=$2} /^MemFree/{f=$2} END{print (a?a:f)}' /proc/meminfo 2>/dev/null)"
p SIZE "$(wc -c < "$FILE" 2>/dev/null)"
"""

FLASH_SCRIPT = r"""
FIRMWARE="$1"
MODE="$2"
CHECK="$3"

LOG=/tmp/sysupgrade.log
RCF=/tmp/sysupgrade.rc

if [ ! -f "$FIRMWARE" ]; then
    echo "ERROR: firmware file not found: $FIRMWARE"
    exit 1
fi

if ! command -v sysupgrade >/dev/null 2>&1; then
    echo "ERROR: sysupgrade not found on this router"
    exit 1
fi

OPT=""
if [ "$MODE" = "wipe" ]; then
    OPT="-n"
fi

if [ "$CHECK" != "skip" ]; then
    echo "Checking image with sysupgrade..."
    if ! sysupgrade $OPT -T "$FIRMWARE" </dev/null; then
        echo "ERROR: image rejected by sysupgrade. Nothing was written."
        exit 1
    fi
fi

rm -f "$LOG" "$RCF"
echo "Starting sysupgrade and monitoring its handoff..."

(
    trap '' HUP
    sysupgrade $OPT -v "$FIRMWARE" >"$LOG" 2>&1
    RC=$?
    echo "$RC" >"$RCF"
) </dev/null >/dev/null 2>&1 &

i=0
while [ "$i" -lt 15 ]; do
    if [ -f "$RCF" ]; then
        RC="$(cat "$RCF" 2>/dev/null)"
        LOGTEXT="$(cat "$LOG" 2>/dev/null)"

        if [ "$RC" = "0" ]; then
            echo "sysupgrade returned success. Router should now write the image and reboot."
            exit 0
        fi

        if printf '%s\n' "$LOGTEXT" | grep -Eqi \
            'Commencing upgrade|Closing all shell sessions|Switching to ramdisk|Performing system upgrade'; then
            echo "WARN: sysupgrade returned code $RC after the upgrade handoff began."
            echo "WARN: This is not proof of a successful flash; checking router shutdown and reboot next."
            printf '%s\n' "$LOGTEXT"
            exit 0
        fi

        echo "ERROR: sysupgrade exited with code $RC before an upgrade handoff was confirmed."
        echo "Router log:"
        cat "$LOG" 2>/dev/null
        exit 1
    fi

    if [ -s "$LOG" ] && grep -Eqi \
        'Commencing upgrade|Closing all shell sessions|Switching to ramdisk|Performing system upgrade' "$LOG"; then
        echo "WARN: OpenWrt upgrade handoff detected; SSH may close during reboot."
        cat "$LOG" 2>/dev/null
        exit 0
    fi

    sleep 1
    i=$((i + 1))
done

if [ -s "$LOG" ]; then
    echo "WARN: sysupgrade has started but has not returned yet."
    echo "Continuing with router shutdown/reboot monitoring."
    cat "$LOG" 2>/dev/null
    exit 0
fi

echo "ERROR: sysupgrade did not create a log or show an upgrade handoff."
echo "The flash was not confirmed as started. Check router logs and firmware compatibility."
exit 1
"""


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


class FirmwareManager:
    def __init__(self, ssh_manager, file_transfer):
        self.ssh = ssh_manager
        self.transfer = file_transfer

    @staticmethod
    def sha256(path):
        digest = hashlib.sha256()
        with open(path, "rb") as file:
            for chunk in iter(lambda: file.read(4 * 1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _local_contains(path, text):
        needle = text.encode("utf-8", "ignore")
        if not needle:
            return None

        keep = len(needle) - 1
        tail = b""

        with open(path, "rb") as file:
            while True:
                chunk = file.read(4 * 1024 * 1024)

                if not chunk:
                    return False

                data = tail + chunk

                if needle in data:
                    return True

                tail = data[-keep:] if keep else b""

    def remote_size(self, remote_path):
        status, out, _ = self.ssh.execute_command(
            "wc -c < " + shlex.quote(remote_path),
            timeout=20
        )

        return _int(out) if status == 0 else None

    def preflight(self, remote_path, remote_dir):
        status, out, err = self.ssh.execute_command(
            "sh -c " + shlex.quote(PREFLIGHT) + " pre "
            + shlex.quote(remote_path) + " "
            + shlex.quote(remote_dir),
            timeout=30
        )

        raw = {}

        for line in (out or "").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                raw[key] = value.strip()

        supported = (
            raw.get("OPENWRT") == "1"
            and bool(raw.get("SYSUPGRADE"))
        )

        return {
            "supported": supported,
            "reason": "" if supported else (
                "This router has no OpenWrt sysupgrade. "
                "No other flashing method is implemented, "
                "so it will not be flashed."
            ),
            "tmp_free_kb": _int(raw.get("TMPFREE")),
            "mem_free_kb": _int(raw.get("MEMFREE")),
            "remote_size": _int(raw.get("SIZE")),
        }

    def check_compatibility(
        self, remote_path, board_name="", local_path=None
    ):
        status, out, err = self.ssh.execute_command(
            "sysupgrade -T " + shlex.quote(remote_path)
            + " 2>&1 </dev/null",
            timeout=120
        )

        result = {
            "compatible": status == 0,
            "output": ((out or "") + (err or "")).strip(),
            "board": board_name,
            "board_in_image": None,
        }

        if board_name:
            if local_path and os.path.isfile(local_path):
                result["board_in_image"] = self._local_contains(
                    local_path, board_name
                )
            else:
                s, o, _ = self.ssh.execute_command(
                    "grep -a -c -F -- "
                    + shlex.quote(board_name) + " "
                    + shlex.quote(remote_path)
                    + " 2>/dev/null",
                    timeout=60
                )

                if (o or "").strip().isdigit():
                    result["board_in_image"] = (
                        int(o.strip()) > 0
                    )

        return result

    def snapshot_config(self):
        status, out, err = self.ssh.execute_command(
            "uci export modemwatch 2>/dev/null; "
            "echo ====; "
            "uci export network 2>/dev/null",
            timeout=30
        )

        return out or ""

    def ensure_on_router(
        self,
        local_path,
        remote_path,
        skip_if_same=True,
        known_remote_size=None
    ):
        if not os.path.isfile(local_path):
            print("[ERROR] Firmware not found:", local_path)
            return False, False

        local_size = os.path.getsize(local_path)

        existing = (
            known_remote_size
            if known_remote_size is not None
            else self.remote_size(remote_path)
        )

        if skip_if_same and existing == local_size:
            print(
                f"[SKIP] Firmware already exists on router "
                f"({local_size} bytes); upload skipped."
            )
            return True, False

        if not self.transfer.upload_file(
            local_path, remote_path
        ):
            return False, False

        router_size = self.remote_size(remote_path)

        if router_size != local_size:
            print(
                f"[FAIL] Upload size mismatch: "
                f"local {local_size}, router {router_size}"
            )
            return False, True

        print("[PASS] Upload complete; file size matches.")
        return True, True

    def upload_firmware(self, local_path, remote_path):
        ok, _ = self.ensure_on_router(
            local_path,
            remote_path,
            skip_if_same=False
        )

        return ok

    def flash_log(self):
        status, out, err = self.ssh.execute_command(
            "echo '--- sysupgrade.log ---'; "
            "cat /tmp/sysupgrade.log 2>&1; "
            "echo '--- sysupgrade.rc ---'; "
            "cat /tmp/sysupgrade.rc 2>&1; "
            "echo '--- tools ---'; "
            "for t in sysupgrade ubus; do "
            "printf '%s: ' \"$t\"; "
            "command -v \"$t\" || echo MISSING; "
            "done; "
            "echo '--- memory ---'; "
            "head -n 5 /proc/meminfo 2>&1; "
            "echo '--- /tmp ---'; "
            "ls -lh /tmp 2>/dev/null | head -20; "
            "echo '--- recent system log ---'; "
            "logread 2>/dev/null | tail -30",
            timeout=25
        )

        return ((out or "") + (err or "")).strip()

    def execute_update(
        self,
        firmware_path,
        keep_settings=True,
        already_checked=True
    ):
        mode = "keep" if keep_settings else "wipe"
        check = "skip" if already_checked else "run"

        command = (
            "sh -c " + shlex.quote(FLASH_SCRIPT) + " flash "
            + shlex.quote(firmware_path) + " "
            + mode + " " + check
        )

        print(
            f"\nStarting permanent firmware flash... "
            f"(flash method v{FLASH_VERSION})"
        )

        try:
            status, output, error = self.ssh.execute_command(
                command,
                timeout=45
            )

        except Exception as exc:
            print(
                "[ERROR] SSH command failed while starting sysupgrade:",
                exc
            )
            print(
                "[INFO] Flash state is unknown. "
                "Do not power-cycle the router."
            )
            return False

        output = output or ""
        error = error or ""

        combined = output + "\n" + error

        if output.strip():
            print(output.rstrip())

        if error.strip():
            print(error.rstrip())

        handoff_markers = (
            "Commencing upgrade",
            "Closing all shell sessions",
            "Switching to ramdisk",
            "Performing system upgrade",
        )

        handoff_seen = any(
            marker.lower() in combined.lower()
            for marker in handoff_markers
        )

        if status == 0:
            print(
                "[PASS] Upgrade command accepted. "
                "Now monitoring router shutdown and reboot."
            )
            return True

        if handoff_seen:
            print(
                "[WARN] OpenWrt began the upgrade handoff "
                "but the SSH/ubus connection closed "
                "before a normal exit status was returned."
            )

            print(
                "[INFO] This is not final flash success. "
                "The router must reboot and pass "
                "post-flash verification."
            )

            return True

        if (
            "ERROR:" in combined
            or "image rejected" in combined.lower()
        ):
            print(
                "[FAIL] Sysupgrade reported an explicit error."
            )
            print(
                "[INFO] Firmware was not confirmed as started."
            )
            return False

        print(
            f"[WARN] Sysupgrade command returned status {status} "
            "without a confirmed upgrade-handoff marker."
        )

        print(
            "[INFO] Flash state is unknown. "
            "Do not start another flash; "
            "check router availability and logs first."
        )

        return False
