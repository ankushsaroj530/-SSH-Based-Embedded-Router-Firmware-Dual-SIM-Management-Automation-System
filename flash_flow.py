import os
import posixpath
import time
from concurrent.futures import ThreadPoolExecutor

from modules.ui import ask_yes_no, fmt_time


def _find_local(ctx, value):
    value = value.strip().strip("\"' ")
    if not value:
        return None
    candidates = (
        value,
        os.path.join(ctx["base_dir"], value),
        os.path.join(ctx["firmware_dir"], os.path.basename(value)),
    )
    for candidate in candidates:
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def choose_file(ctx, preset):
    if preset:
        path = _find_local(ctx, preset)
        if path:
            return path
        print("[ERROR] Firmware file not found:", preset)

    firmware_dir = ctx["firmware_dir"]
    files = []
    if os.path.isdir(firmware_dir):
        files = sorted(f for f in os.listdir(firmware_dir)
                       if os.path.isfile(os.path.join(firmware_dir, f))
                       and not f.startswith("."))

    if not files:
        return _find_local(ctx, input("Firmware file path: "))

    print("\nFirmware files in", firmware_dir)
    for number, name in enumerate(files, 1):
        size = os.path.getsize(os.path.join(firmware_dir, name))
        print(f"  {number}. {name} ({size} bytes)")

    wanted = ctx["config"]["automation"].get("firmware_file", "")
    default = files.index(wanted) + 1 if wanted in files else 1
    answer = input(f"Choose a number or type a path [{default}]: ").strip()
    if not answer:
        answer = str(default)
    if answer.isdigit() and 1 <= int(answer) <= len(files):
        return os.path.join(firmware_dir, files[int(answer) - 1])
    return _find_local(ctx, answer)


def _show_flash_log(ssh, firmware):
    """Prints the router's own flash log if the connection still works.
    Returns the text ('' if it could not be read)."""
    try:
        if not ssh.ensure_connected():
            print("[INFO] SSH is not connected, cannot read the flash log.")
            return ""
        text = firmware.flash_log()
        if text:
            print("\nRouter flash log:\n" + text)
        return text
    except Exception as error:
        print("[INFO] Could not read the flash log:", error)
        return ""


def run_flash(ctx, preset=None):
    """Menu option 1. Never flashes without the user typing FLASH."""
    config = ctx["config"]
    ssh = ctx["ssh"]
    firmware = ctx["firmware"]
    info = ctx["info"]
    sim = ctx["sim"]
    reboot = ctx["reboot"]
    st = ctx["fw"]
    times = []

    def mark(label, started):
        times.append((label, time.time() - started))

    print("\n========================================")
    print("          FIRMWARE FLASHING")
    print("========================================")

    local = choose_file(ctx, preset)
    if not local:
        print("[ERROR] No firmware file selected.")
        return

    filename = os.path.basename(local)
    size = os.path.getsize(local)
    remote_dir = config["remote_firmware_directory"]
    remote_path = posixpath.join(remote_dir, filename)

    st.update(filename=filename, sha256="NOT AVAILABLE",
              compat="NOT CHECKED", upload="NOT PERFORMED",
              flash="NOT PERFORMED", retention="NOT AVAILABLE",
              verify="NOT AVAILABLE")
    print("File    :", filename, f"({size} bytes)")

    # ---- the only question before the automatic part
    keep = ask_yes_no("\nKeep the existing router configuration and retain "
                      "current settings?", True)

    t_total = time.time()

    # ---- 1. read router + preflight + SHA, all at once
    t = time.time()
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_facts = pool.submit(info.collect)
        f_pre = pool.submit(firmware.preflight, remote_path, remote_dir)
        f_sha = pool.submit(firmware.sha256, local)
        facts, pre, st["sha256"] = (f_facts.result(), f_pre.result(),
                                    f_sha.result())
    mark("Read router and preflight", t)

    if not facts["ok"]:
        print("[ERROR] Could not read router information. Not flashing.")
        st["compat"] = "NOT AVAILABLE (router unreadable)"
        return

    print("SHA-256 (report only):", st["sha256"])
    print("Model            :", facts["model"] or "NOT AVAILABLE")
    print("Board            :", facts["board"] or "NOT AVAILABLE")
    print("Hardware version :", facts["hw_version"] or "NOT AVAILABLE")
    print("Operating system :", facts["os"] or "NOT AVAILABLE")
    print("Architecture     :", facts["arch"] or "NOT AVAILABLE")

    if not pre["supported"]:
        print("\n[STOP]", pre["reason"])
        st["compat"] = "NOT SUPPORTED"
        return
    print("Flash method     : sysupgrade")

    size_kb = size // 1024 + 1
    existing_kb = (pre["remote_size"] or 0) // 1024
    needed = max(0, size_kb - existing_kb) + 512
    if pre["tmp_free_kb"] is not None and needed > pre["tmp_free_kb"]:
        print(f"\n[STOP] Not enough free space in {remote_dir}: need about "
              f"{needed} KB, free {pre['tmp_free_kb']} KB.")
        st["upload"] = "FAIL (no space)"
        return
    if pre["mem_free_kb"] is not None and pre["mem_free_kb"] < size_kb * 2:
        print(f"[WARN] Free RAM is {pre['mem_free_kb']} KB. A flash of "
              f"{size_kb} KB can be tight on low-memory routers.")

    # ---- 2. upload and config snapshot at the same time
    t = time.time()
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_up = pool.submit(
            firmware.ensure_on_router, local, remote_path,
            config.get("skip_upload_if_same_size", True),
            pre["remote_size"])
        f_snap = pool.submit(firmware.snapshot_config) if keep else None
        (ok, uploaded) = f_up.result()
        before = f_snap.result() if f_snap else ""
    mark("Upload" if uploaded else "Upload (skipped)", t)

    if not ok:
        st["upload"] = "FAIL"
        print("[STOP] Upload failed. Nothing was flashed.")
        return
    st["upload"] = "PASS (uploaded)" if uploaded else \
        "PASS (already on router)"

    # ---- 3. compatibility (nothing is written)
    t = time.time()
    print("\nChecking compatibility (sysupgrade -T, nothing is written)...")
    compat = firmware.check_compatibility(remote_path, facts["board"],
                                          local_path=local)
    mark("Compatibility check", t)

    if compat["output"]:
        print(compat["output"])
    if compat["board_in_image"] is True:
        print(f"[INFO] Board name '{compat['board']}' appears in the image.")
    elif compat["board_in_image"] is False:
        print(f"[WARN] Board name '{compat['board']}' was not found "
              "in the image.")

    if not compat["compatible"]:
        st["compat"] = "FAIL (sysupgrade rejected the image)"
        print("\n[STOP] The router rejected this image. It will not be "
              "flashed, and this tool never forces a flash.")
        return
    st["compat"] = "PASS (sysupgrade accepted the image)"
    print("[PASS] The router accepts this image")

    # ---- 4. the one confirmation
    print("\n----------------------------------------")
    print("About to write the firmware to flash PERMANENTLY.")
    print("  File     :", filename)
    print("  Router   :", ctx["hostname"], "-", facts["model"] or "unknown")
    print("  Settings :", "KEPT" if keep else "WIPED (factory defaults)")
    print("  Image    : accepted by sysupgrade")
    print("Do not power off the router until it is back online.")
    print("----------------------------------------")
    if input("Type FLASH to continue: ").strip() != "FLASH":
        print("[INFO] Cancelled. Nothing was flashed.")
        st["flash"] = "CANCELLED"
        return

    # ---- 5. flash, wait, reconnect
    t_flash = time.time()
    if not firmware.execute_update(remote_path, keep, already_checked=True):
        st["flash"] = "FAIL (not started)"
        return

    write_wait = int(config.get("flash_write_timeout", 90))
    came_back = reboot.wait_for_device(
        ctx["hostname"], ctx["port"],
        timeout=int(config.get("reboot_timeout", 420)),
        down_timeout=write_wait)

    if not reboot.went_down:
        print(f"[FAIL] The router did not go offline within {write_wait}s, "
              "so it did not reboot. The flash status is unknown.")
        text = _show_flash_log(ssh, firmware)
        if "can't open '/tmp/sysupgrade.log'" in text and \
                "can't open '/tmp/sysupgrade.rc'" in text:
            print("\n[HINT] sysupgrade was never started on the router "
                  "(no log and no exit code).")
            print("       Check that modules\\firmware_manager.py is the "
                  "latest version and that the router log above lists")
            print("       'tools on router'. Paste it here if it still "
                  "fails.")
        st["flash"] = "FAIL (router did not reboot)"
        return

    if not came_back:
        st["flash"] = "FAIL (router did not come back)"
        return

    if not ssh.reconnect(attempts=60, delay=1):
        print("[INFO] Router is up but SSH login failed. Restart the "
              "program.")
        st["flash"] = "PASS (rebooted; SSH login failed afterwards)"
        return

    print("[PASS] Reconnected after flash")
    st["flash"] = "PASS (router rebooted)"
    times.append(("  write + shutdown (router)", reboot.down_seconds))
    times.append(("  boot (router)", reboot.up_seconds))
    mark("Flash + reboot + reconnect", t_flash)

    # ---- 6. verification, all at once
    t = time.time()
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_after = pool.submit(info.collect)
        f_snap = pool.submit(firmware.snapshot_config) if keep else None
        f_sim = pool.submit(sim.detect, 0)
        after = f_after.result()
        after_snap = f_snap.result() if f_snap else ""
        data = f_sim.result()
    mark("Verification", t)

    problems = []
    if after["uptime"] is None or after["uptime"] > 1200:
        problems.append("uptime does not look like a fresh boot")
    if keep:
        if after_snap == before:
            st["retention"] = ("KEPT (modemwatch and network configuration "
                               "unchanged)")
        else:
            st["retention"] = "KEEP REQUESTED but configuration differs"
            problems.append("modemwatch/network configuration changed")
    else:
        st["retention"] = "WIPED (as requested)"

    st["verify"] = "PASS" if not problems else "FAIL (" + \
        "; ".join(problems) + ")"
    print("Firmware now on router:", after["os"] or "NOT AVAILABLE")
    print("Configuration retention:", st["retention"])
    print("Post-flash verification:", st["verify"])

    # ---- 7. SIM state, read once (the log is empty right after a boot)
    sim.print_report({"data": data, "lines": []}, info)
    if any(data["sims"][n]["label"] == "UNKNOWN" for n in (1, 2)):
        print("\nmodemwatch is still starting after the reboot. Run menu "
              "option 2 in about 1 to 2 minutes for the SIM results.")

    # ---- timings
    print("\n---------------- TIMINGS ----------------")
    for label, seconds in times:
        print(f"  {label:<30} {fmt_time(seconds)}")
    print(f"  {'TOTAL':<30} {fmt_time(time.time() - t_total)}")
    print("The write/shutdown/boot time is the router's own and cannot be "
          "shortened from here.")
    print("-----------------------------------------")
    print("\nNext: menu options 3 to 7 for logs, SIM configuration and the "
          "health check.")