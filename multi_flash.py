import os
import posixpath
import time

from modules.flash_flow import choose_file
from modules.ui import ask_yes_no, fmt_time
from modules.stages import run_parallel, banner, run_pipeline, print_summary


def prepare(rt, ctx):
    """Read, upload and check. Nothing is flashed here."""
    config, fm = ctx["config"], rt.firmware
    local, keep = ctx["local"], ctx["keep"]
    filename = os.path.basename(local)
    size = os.path.getsize(local)
    remote_dir = config["remote_firmware_directory"]
    remote_path = posixpath.join(remote_dir, filename)

    rt.ready = False
    rt.fw = dict(filename=filename, sha256=ctx["sha"],
                 compat="NOT CHECKED", upload="NOT PERFORMED",
                 flash="NOT PERFORMED", retention="NOT AVAILABLE",
                 verify="NOT AVAILABLE")

    facts = rt.info.collect()
    if not facts["ok"]:
        print("[STOP] Could not read router information.")
        rt.fw["compat"] = "NOT AVAILABLE (router unreadable)"
        return

    print("Model            :", facts["model"] or "NOT AVAILABLE")
    print("Board            :", facts["board"] or "NOT AVAILABLE")
    print("Hardware version :", facts["hw_version"] or "NOT AVAILABLE")
    print("Operating system :", facts["os"] or "NOT AVAILABLE")
    print("Architecture     :", facts["arch"] or "NOT AVAILABLE")

    pre = fm.preflight(remote_path, remote_dir)
    if not pre["supported"]:
        print("[STOP]", pre["reason"])
        rt.fw["compat"] = "NOT SUPPORTED"
        return

    size_kb = size // 1024 + 1
    existing_kb = (pre["remote_size"] or 0) // 1024
    needed = max(0, size_kb - existing_kb) + 512
    if pre["tmp_free_kb"] is not None and needed > pre["tmp_free_kb"]:
        print(f"[STOP] Not enough free space in {remote_dir}: need about "
              f"{needed} KB, free {pre['tmp_free_kb']} KB.")
        rt.fw["upload"] = "FAIL (no space)"
        return
    if pre["mem_free_kb"] is not None and pre["mem_free_kb"] < size_kb * 2:
        print(f"[WARN] Free RAM is {pre['mem_free_kb']} KB, which can be "
              "tight for this image.")

    ok, uploaded = fm.ensure_on_router(
        local, remote_path, config.get("skip_upload_if_same_size", True),
        pre["remote_size"])
    if not ok:
        rt.fw["upload"] = "FAIL"
        print("[STOP] Upload failed. Nothing was flashed.")
        return
    rt.fw["upload"] = ("PASS (uploaded)" if uploaded
                       else "PASS (already on router)")

    print("Checking compatibility (sysupgrade -T, nothing is written)...")
    compat = fm.check_compatibility(remote_path, facts["board"], local)
    if compat["output"]:
        print(compat["output"])
    if compat["board_in_image"] is True:
        print(f"[INFO] Board '{compat['board']}' appears in the image.")
    elif compat["board_in_image"] is False:
        print(f"[WARN] Board '{compat['board']}' was not found in the "
              "image.")

    if not compat["compatible"]:
        rt.fw["compat"] = "FAIL (sysupgrade rejected the image)"
        print("[STOP] The router rejected this image. It will not be "
              "flashed.")
        return
    rt.fw["compat"] = "PASS (sysupgrade accepted the image)"
    print("[PASS] The router accepts this image")

    rt.before = fm.snapshot_config() if keep else ""
    rt.facts = facts
    rt.remote_path = remote_path
    rt.ready = True


def flash(rt, ctx):
    config, keep, fm = ctx["config"], ctx["keep"], rt.firmware

    if not fm.execute_update(rt.remote_path, keep, already_checked=True):
        rt.fw["flash"] = "FAIL (not started)"
        return

    write_wait = int(config.get("flash_write_timeout", 90))
    boot_timeout = int(config.get("reboot_timeout", 420))

    if rt.shared:
        # The temporary address disappears with the reboot. Wait for the
        # router to go down, then claim it again (matched by MAC).
        rt.addressed = False
        came_back = False
        if rt.reboot.wait_down(rt.address, rt.port, write_wait):
            print("[INFO] Router is writing the firmware and rebooting. "
                  "Waiting for it to come back on the shared IP...")
            started_up = time.time()
            came_back = ctx["addr"].reclaim(rt, boot_timeout)
            rt.reboot.up_seconds = time.time() - started_up
            if came_back:
                print(f"[PASS] Router is back online "
                      f"({int(rt.reboot.up_seconds)}s)")
            else:
                print(f"[FAIL] Router did not come back within "
                      f"{boot_timeout} seconds")
    else:
        came_back = rt.reboot.wait_for_device(
            rt.address, rt.port, boot_timeout, write_wait)

    if not rt.reboot.went_down:
        print(f"[FAIL] The router did not go offline within {write_wait}s, "
              "so it did not reboot. The flash status is unknown.")
        try:
            print(fm.flash_log())
        except Exception as error:
            print("[WARN] Could not read the router flash log:", error)
        rt.fw["flash"] = "FAIL (router did not reboot)"
        return

    if not came_back:
        rt.fw["flash"] = "FAIL (router did not come back)"
        rt.connected = False
        rt.error = "did not come back after flash"
        return

    if rt.shared and rt.ssh.is_connected():
        pass  # the address claim already logged in
    elif not rt.ssh.reconnect(attempts=90, delay=2):
        print("[INFO] Router is up but SSH login failed. If its WAN IP "
              "changed, restart the program with the new address.")
        rt.fw["flash"] = "PASS (rebooted; SSH login failed afterwards)"
        rt.connected = False
        rt.error = "SSH login failed after flash"
        return

    print("[PASS] Reconnected after flash")
    rt.fw["flash"] = "PASS (router rebooted)"

    after = rt.info.collect()
    problems = []
    if after["uptime"] is None or after["uptime"] > 1800:
        problems.append("uptime does not look like a fresh boot")
    if keep:
        if fm.snapshot_config() == rt.before:
            rt.fw["retention"] = ("KEPT (modemwatch and network "
                                  "configuration unchanged)")
        else:
            rt.fw["retention"] = "KEEP REQUESTED but configuration differs"
            problems.append("modemwatch/network configuration changed")
    else:
        rt.fw["retention"] = "WIPED (as requested)"

    rt.fw["verify"] = ("PASS" if not problems
                       else "FAIL (" + "; ".join(problems) + ")")
    print("Firmware now on router:", after["os"] or "NOT AVAILABLE")
    print("Configuration retention:", rt.fw["retention"])
    print("Post-flash verification:", rt.fw["verify"])


def flash_all(routers, ctx, preset=None):
    """The only manual part: it never flashes without the user typing
    FLASH. Returns the list of routers that were flashed and then tested
    by the automatic pipeline (empty if nothing was flashed)."""
    out, config = ctx["out"], ctx["config"]
    live = [r for r in routers if r.connected]
    if not live:
        print("[ERROR] No connected router.")
        return []

    banner("FIRMWARE FLASHING (manual, needs your confirmation)")
    local = choose_file(ctx, preset)
    if not local:
        print("[ERROR] No firmware file selected.")
        return []

    keep = ask_yes_no("\nKeep the existing router configuration and retain "
                      "current settings (for all routers)?", True)

    print("\nCalculating SHA-256 (for the report only)...")
    sha = live[0].firmware.sha256(local)
    print("File    :", os.path.basename(local),
          f"({os.path.getsize(local)} bytes)")
    print("SHA-256 :", sha)

    ctx2 = dict(ctx, local=local, keep=keep, sha=sha)
    started = time.time()
    run_parallel(live, out, lambda r: prepare(r, ctx2),
                 "Preparing every router: read, upload, compatibility check "
                 "(nothing is flashed yet)")

    ready = [r for r in live if r.ready]
    print("\nReadiness:")
    for rt in live:
        mark = "READY" if rt.ready else "NOT READY"
        print(f"  {rt.label:<30}{mark:<11}{rt.fw.get('compat', '')}")

    if not ready:
        print("\n[STOP] No router can be flashed.")
        return []

    print("\n----------------------------------------")
    print("About to write the firmware to flash PERMANENTLY on:")
    for rt in ready:
        print(f"  {rt.label}  -  {rt.facts['model'] or 'unknown model'}")
    print("Settings :", "KEPT" if keep else "WIPED (factory defaults)")
    print("Do not power off any router until it is back online.")
    print("----------------------------------------")
    answer = input(f"Type FLASH to flash these {len(ready)} router(s): ")
    if answer.strip() != "FLASH":
        print("[INFO] Cancelled. Nothing was flashed.")
        for rt in ready:
            rt.fw["flash"] = "CANCELLED"
        return []

    run_parallel(ready, out, lambda r: flash(r, ctx2),
                 "Flashing, rebooting and reconnecting")
    print(f"[TIME] Prepare + flash total {fmt_time(time.time() - started)}")

    flashed = [r for r in ready if r.connected
               and r.fw.get("flash", "").startswith("PASS")]
    if flashed:
        run_pipeline(flashed, ctx, post_flash=True)
    else:
        print_summary(routers)
    return flashed