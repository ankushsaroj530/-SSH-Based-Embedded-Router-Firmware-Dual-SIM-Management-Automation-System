import time
from concurrent.futures import ThreadPoolExecutor

from modules.ui import fmt_time


def banner(title):
    print("\n========================================")
    print(title)
    print("========================================")


def run_parallel(routers, out, func, title=None):
    """Runs func(router) for every router at the same time."""
    if title:
        banner(title)
    started = time.time()

    def job(rt):
        with out.bind(rt.label):
            try:
                func(rt)
            except Exception as error:
                rt.error = str(error)
                print(f"[ERROR] {error}")

    with ThreadPoolExecutor(max_workers=max(1, len(routers))) as pool:
        list(pool.map(job, routers))

    if title:
        print(f"[TIME] finished in {fmt_time(time.time() - started)}")


# ---------- the stages (each one runs on one router) ----------
def stage_detect(rt, wait):
    data = rt.sim.detect(wait=wait, announce=True)
    rt.last_detect = data
    rt.sim.print_report({"data": data, "lines": []}, rt.info)


def stage_info(rt, config):
    if config.get("query_modem_at", False):
        data = rt.info.collect()
        if not rt.info.query_modem_at(data["ports"]):
            print("[WARN] No modem port answered an AT command.")
    rt.info.show()


def stage_config(rt, wait, reuse):
    data = rt.last_detect if reuse else None
    rt.sim_result = rt.sim.run_auto(wait=wait, data=data)


def stage_final(rt, report_dir):
    # report_host is unique per router, so two routers on one IP never
    # overwrite each other's report file.
    rt.results = rt.health.final_report(
        rt.fw, rt.report_host, report_dir, rt.info.at_cache)


def stage_logs(rt):
    rt.logs.show()


# ---------- summary ----------
def print_summary(routers):
    banner("SUMMARY")
    print(f"{'Router':<30}{'SIM1':<11}{'SIM2':<11}{'Overall':<9}"
          f"{'Flash':<26}SIM configuration")
    print("-" * 106)
    for rt in routers:
        if not rt.connected:
            print(f"{rt.label:<30}NOT CONNECTED ({rt.error or 'unknown'})")
            continue
        sims = rt.last_detect["sims"] if rt.last_detect else None
        s1 = sims[1]["label"] if sims else "N/A"
        s2 = sims[2]["label"] if sims else "N/A"
        config = rt.sim_result["summary"] if rt.sim_result else "N/A"
        overall = rt.results["overall"] if rt.results else "N/A"
        flash = rt.fw.get("flash", "-")[:24]
        print(f"{rt.label:<30}{s1:<11}{s2:<11}{overall:<9}"
              f"{flash:<26}{config}")
    print("-" * 106)


# ---------- the automatic sequence ----------
def run_pipeline(routers, ctx, post_flash=False):
    config, out = ctx["config"], ctx["out"]
    report_dir = ctx["report_dir"]
    wait = int(config.get("post_flash_detect_wait_seconds", 150)
               if post_flash else config.get("detect_wait_seconds", 45))
    routers = [r for r in routers if r.connected]
    if not routers:
        print("[ERROR] No connected router.")
        return

    started = time.time()
    banner(f"AUTOMATIC TEST - {len(routers)} router(s) in parallel")

    run_parallel(routers, out, lambda r: stage_detect(r, wait),
                 "1/5  SIM detection")
    run_parallel(routers, out, lambda r: stage_info(r, config),
                 "2/5  Router and modem information")
    run_parallel(routers, out, lambda r: stage_config(r, wait, True),
                 "3/5  SIM configuration")
    run_parallel(routers, out, lambda r: stage_final(r, report_dir),
                 "4/5  Final router and SIM report")
    print_summary(routers)
    run_parallel(routers, out, stage_logs, "5/5  Important router logs")

    print(f"\n[TIME] Automatic test total {fmt_time(time.time() - started)}")
    print(f"[INFO] Full output per router is saved in: {ctx['log_dir']}")