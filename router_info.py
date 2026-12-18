import re
import shlex
from concurrent.futures import ThreadPoolExecutor

NA = "NOT AVAILABLE"
MAC_PATTERN = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")

MODEM_VENDORS = {
    "2cb7": "Fibocom", "2c7c": "Quectel", "1e0e": "SIMCom",
    "12d1": "Huawei", "19d2": "ZTE", "05c6": "Qualcomm", "1bc7": "Telit",
}

ACT_NAMES = {
    "0": "GSM", "2": "UMTS", "3": "GSM/EGPRS", "4": "HSDPA", "5": "HSUPA",
    "6": "HSPA", "7": "LTE", "13": "5G NR",
}

COLLECT = r'''
[ -r /etc/openwrt_release ] && . /etc/openwrt_release
[ -r /etc/os-release ] && . /etc/os-release
p() { printf '%s=%s\n' "$1" "$2"; }
p MODEL "$(cat /tmp/sysinfo/model 2>/dev/null)"
p BOARD "$(cat /tmp/sysinfo/board_name 2>/dev/null)"
if [ -n "$DISTRIB_DESCRIPTION" ]; then p OS "$DISTRIB_DESCRIPTION"; else p OS "$PRETTY_NAME"; fi
p TARGET "$DISTRIB_TARGET"
p PKGARCH "$DISTRIB_ARCH"
p MACHINE "$(uname -m)"
p KERNEL "$(uname -r)"
p UPTIME "$(cut -d' ' -f1 /proc/uptime 2>/dev/null)"
p CPU "$(grep -m1 -i -E 'cpu model|model name|system type' /proc/cpuinfo 2>/dev/null | cut -d: -f2)"
p HWREV "$(grep -m1 -i -E '^(revision|hardware)' /proc/cpuinfo 2>/dev/null | cut -d: -f2)"
p ROUTER_TIME "$(date +%H:%M:%S)"
p LAN_IP "$(uci -q get network.lan.ipaddr 2>/dev/null)"
p SYSUPGRADE "$(command -v sysupgrade)"
p MODE_VALUE "$(uci -q get @MODE_KEY@ 2>/dev/null)"
p SELECTED_VALUE "$(uci -q get @SELECTED_KEY@ 2>/dev/null)"
WDEV="$(ubus call network.interface.wan status 2>/dev/null | jsonfilter -e '@.l3_device' 2>/dev/null)"
[ -z "$WDEV" ] && WDEV="$(ubus call network.interface.wan status 2>/dev/null | jsonfilter -e '@.device' 2>/dev/null)"
[ -z "$WDEV" ] && WDEV="$(uci -q get network.wan.device 2>/dev/null)"
[ -z "$WDEV" ] && WDEV="$(uci -q get network.wan.ifname 2>/dev/null)"
[ -z "$WDEV" ] && WDEV="$(ip route show default 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')"
WDEV="${WDEV%% *}"
p WAN_DEV "$WDEV"
if [ -n "$WDEV" ]; then
  p WAN_MAC "$(cat /sys/class/net/$WDEV/address 2>/dev/null)"
  p WAN_IP "$(ip -4 addr show dev $WDEV 2>/dev/null | awk '/inet /{print $2; exit}' | cut -d/ -f1)"
fi
p WAN_PROTO "$(uci -q get network.wan.proto 2>/dev/null)"
p DEFROUTE "$(ip route show default 2>/dev/null | head -n 1)"
for d in /sys/bus/usb/devices/*; do
  [ -f "$d/idVendor" ] || continue
  v=$(cat "$d/idVendor" 2>/dev/null)
  [ "$v" = "1d6b" ] && continue
  pr=$(cat "$d/idProduct" 2>/dev/null)
  p USB "$v:$pr|$(cat "$d/manufacturer" 2>/dev/null)|$(cat "$d/product" 2>/dev/null)"
done
p PORTS "$(ls /dev/ttyUSB* /dev/ttyACM* /dev/cdc-wdm* 2>/dev/null | tr '\n' ' ')"
'''


def uptime_text(seconds):
    if seconds is None:
        return NA
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h {minutes:02d}m {secs:02d}s"


class RouterInfo:

    def __init__(self, ssh_manager, sim_manager, hostname):
        self.ssh = ssh_manager
        self.sim = sim_manager
        self.hostname = hostname
        self.at_cache = {}

    # ---------- one SSH call collects almost everything ----------
    def collect(self):
        cfg = self.sim.cfg
        script = (COLLECT
                  .replace("@MODE_KEY@",
                           shlex.quote(cfg.get("mode_key", "") or "-"))
                  .replace("@SELECTED_KEY@",
                           shlex.quote(cfg.get("selected_key", "") or "-")))
        status, out, err = self.ssh.execute_command(
            "sh -c " + shlex.quote(script), timeout=40)

        raw, usb = {}, []
        for line in out.splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if key == "USB":
                usb.append(value)
            else:
                raw[key] = value

        uptime = None
        try:
            uptime = int(float(raw.get("UPTIME", "")))
        except ValueError:
            pass

        machine = raw.get("MACHINE", "")
        pkg = raw.get("PKGARCH") or raw.get("TARGET")
        arch = (f"{machine} ({pkg})" if machine and pkg else machine)

        ports = raw.get("PORTS", "").split()
        modem = self._modem(usb, ports)

        mac = raw.get("WAN_MAC", "")
        if not MAC_PATTERN.match(mac) or mac == "00:00:00:00:00:00":
            mac = ""

        return {
            "ok": status == 0 and bool(raw),
            "model": raw.get("MODEL", ""),
            "board": raw.get("BOARD", ""),
            "hw_version": raw.get("HWREV", ""),
            "os": raw.get("OS", ""),
            "arch": arch,
            "cpu": raw.get("CPU", ""),
            "kernel": raw.get("KERNEL", ""),
            "uptime": uptime,
            "uptime_text": uptime_text(uptime),
            "router_time": raw.get("ROUTER_TIME", ""),
            "lan_ip": raw.get("LAN_IP", ""),
            "wan_ip": raw.get("WAN_IP", ""),
            "wan_dev": raw.get("WAN_DEV", ""),
            "wan_mac": mac.upper(),
            "wan_proto": raw.get("WAN_PROTO", ""),
            "defroute": raw.get("DEFROUTE", ""),
            "sysupgrade": raw.get("SYSUPGRADE", ""),
            "mode_value": raw.get("MODE_VALUE", ""),
            "selected_value": raw.get("SELECTED_VALUE", ""),
            "ports": ports,
            "modem": modem,
        }

    @staticmethod
    def _modem(usb, ports):
        chosen = None
        for entry in usb:
            ids, _, rest = entry.partition("|")
            manufacturer, _, product = rest.partition("|")
            vid = ids.split(":")[0]
            candidate = {"usb_id": ids, "vid": vid,
                         "manufacturer": manufacturer.strip(),
                         "model": product.strip()}
            if vid in MODEM_VENDORS:
                chosen = candidate
                break
            if chosen is None:
                chosen = candidate

        modem = {"detected": False, "manufacturer": "", "model": "",
                 "usb_id": "", "status": "NOT DETECTED"}
        if not chosen:
            return modem

        known = chosen["vid"] in MODEM_VENDORS
        if not chosen["manufacturer"] and known:
            chosen["manufacturer"] = (MODEM_VENDORS[chosen["vid"]] +
                                      " (from USB vendor ID)")
        modem.update(chosen)
        modem["detected"] = known or bool(ports)
        if modem["detected"]:
            modem["status"] = ("CONNECTED (ports: " + ", ".join(ports) + ")"
                               if ports else "CONNECTED (USB, no serial "
                               "or QMI port found)")
        else:
            modem["status"] = "USB device present, not recognised as a modem"
        return modem

    # ---------- helpers used by other modules ----------
    def wan_interface_and_mac(self):
        data = self.collect()
        if data["wan_mac"]:
            return data["wan_dev"], data["wan_mac"]
        return None, None

    def firmware_version(self):
        data = self.collect()
        text = data["os"]
        if text and data["kernel"]:
            return f"{text} (kernel {data['kernel']})"
        return text or NA

    # ---------- optional, read-only AT queries ----------
    def _send_at(self, port, command, wait=1):
        q = shlex.quote
        remote = (
            f"dev={q(port)}; tmp=/tmp/.at_out.$$; "
            "stty -F \"$dev\" 115200 raw -echo 2>/dev/null; "
            ": > \"$tmp\"; "
            "cat \"$dev\" > \"$tmp\" 2>/dev/null & pid=$!; "
            f"printf '%s\\r' {q(command)} > \"$dev\" 2>/dev/null; "
            f"sleep {int(wait)}; kill $pid 2>/dev/null; "
            "cat \"$tmp\"; rm -f \"$tmp\""
        )
        status, out, err = self.ssh.execute_command(
            remote, timeout=int(wait) + 15)
        return out

    @staticmethod
    def _lines(text, command):
        lines = []
        for raw in text.replace("\r", "\n").split("\n"):
            line = raw.strip()
            if line and line.upper() != command.upper() and line != "OK":
                lines.append(line)
        return lines

    def query_modem_at(self, ports):
        """Read-only AT commands: CGMR, CGSN, CSQ, COPS?. Opt-in only,
        because modemwatch uses the same modem port."""
        for port in ports:
            if not port.startswith("/dev/tty"):
                continue
            if "OK" not in self._send_at(port, "AT", 1):
                continue

            cache = {"port": port}
            lines = self._lines(self._send_at(port, "AT+CGMR"), "AT+CGMR")
            cache["firmware"] = next(
                (l for l in lines if "ERROR" not in l.upper()
                 and not l.startswith("+")), "")

            for line in self._lines(self._send_at(port, "AT+CGSN"),
                                    "AT+CGSN"):
                match = re.search(r"\b(\d{15})\b", line)
                if match:
                    cache["imei"] = match.group(1)
                    break

            for line in self._lines(self._send_at(port, "AT+CSQ"),
                                    "AT+CSQ"):
                match = re.search(r"\+CSQ:\s*(\d+)\s*,", line)
                if match and int(match.group(1)) != 99:
                    value = int(match.group(1))
                    cache["signal"] = (f"{-113 + 2 * value} dBm "
                                       f"(CSQ {value}/31)")

            for line in self._lines(self._send_at(port, "AT+COPS?"),
                                    "AT+COPS?"):
                match = re.search(r"\+COPS:\s*\d+,\d+,\"[^\"]*\",(\d+)",
                                  line)
                if match:
                    cache["network_type"] = ACT_NAMES.get(
                        match.group(1), "code " + match.group(1))

            self.at_cache = cache
            return cache

        self.at_cache = {}
        return None

    # ---------- display ----------
    def show(self):
        print("\nReading router information...")
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_info = pool.submit(self.collect)
            f_sim = pool.submit(self.sim.detect, 0)
            info, sim = f_info.result(), f_sim.result()

        modem = info["modem"]
        at = self.at_cache

        print("\n========================================")
        print("       ROUTER DEVICE INFORMATION")
        print("========================================\n")
        print(f"Router Model       : {info['model'] or NA}")
        print(f"Board Name         : {info['board'] or NA}")
        print(f"Hardware Version   : {info['hw_version'] or NA}")
        print(f"Firmware Version   : {info['os'] or NA}"
              + (f" (kernel {info['kernel']})" if info["kernel"] else ""))
        print(f"Operating System   : {info['os'] or NA}")
        print(f"CPU Architecture   : {info['arch'] or NA}"
              + (f" - {info['cpu']}" if info["cpu"] else ""))
        print(f"Router IP          : {self.hostname}")
        print(f"LAN IP             : {info['lan_ip'] or NA}")
        print(f"WAN IP             : {info['wan_ip'] or NA}")
        print(f"WAN Interface      : {info['wan_dev'] or NA}")
        print(f"WAN MAC Address    : {info['wan_mac'] or NA}")
        print(f"Router Uptime      : {info['uptime_text']}")
        print(f"Modem Manufacturer : {modem['manufacturer'] or NA}")
        print(f"Modem Model        : {modem['model'] or NA}")
        print(f"IMEI Number        : "
              f"{sim['imei'] or at.get('imei') or NA}")
        print(f"Modem Firmware     : {at.get('firmware') or NA}")
        print(f"Modem Status       : {modem['status']}")
        print(f"Signal Strength    : {at.get('signal') or NA}")
        print(f"Network Type       : {at.get('network_type') or NA}")
        if not at:
            print("\nModem firmware, signal and network type need AT "
                  "commands (not queried).")
        print("\n========================================")
        return info, sim