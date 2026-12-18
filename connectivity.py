import socket
import subprocess


def check_connectivity(hostname, port=22):
    ping_ok = False
    ssh_ok = False

    print("\nChecking connectivity to", hostname)

    try:
        result = subprocess.run(
            ["ping", "-n", "1", "-w", "1000", hostname],
            capture_output=True,
            text=True,
            check=False,
        )
        ping_ok = result.returncode == 0 and "TTL=" in result.stdout.upper()
    except Exception:
        ping_ok = False

    print("[PASS] Ping reachable" if ping_ok
          else "[WARN] Ping failed (device may block ICMP)")

    try:
        with socket.create_connection((hostname, int(port)), timeout=3):
            ssh_ok = True
    except OSError:
        ssh_ok = False

    print(f"[PASS] SSH port {port} open" if ssh_ok
          else f"[FAIL] SSH port {port} closed or unreachable")

    return ping_ok, ssh_ok