import re
import shlex

REG_TEXT = {
    0: "Not registered",
    1: "Registered (home)",
    2: "Searching",
    3: "Registration denied",
    4: "Unknown",
    5: "Registered (roaming)",
}


class ModemManager:
    """Reads modem data through AT commands over SSH.

    The AT port is discovered, never assumed. Only read-only AT
    commands are used.
    """

    def __init__(self, ssh_manager, preferred_port=""):
        self.ssh = ssh_manager
        self.preferred = preferred_port or ""
        self.port = None

    def reset_port(self):
        self.port = None

    def list_candidate_ports(self):
        status, out, err = self.ssh.execute_command(
            "ls -1 /dev/ttyUSB* /dev/ttyACM* 2>/dev/null", timeout=15
        )
        return [
            line.strip() for line in out.splitlines()
            if line.strip().startswith("/dev/")
        ]

    def send_at(self, port, command, wait=1):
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
            remote, timeout=int(wait) + 15
        )
        return out

    def find_at_port(self):
        if self.port:
            return self.port

        candidates = [self.preferred] if self.preferred else []
        candidates += [
            p for p in self.list_candidate_ports() if p not in candidates
        ]

        for port in candidates:
            if "OK" in self.send_at(port, "AT", 1):
                self.port = port
                return port

        return None

    @staticmethod
    def _parse(text, command):
        lines = []
        for raw in text.replace("\r", "\n").split("\n"):
            line = raw.strip()
            if not line or line.upper() == command.upper():
                continue
            lines.append(line)

        ok = "OK" in lines
        lines = [line for line in lines if line != "OK"]
        ok = ok and not any("ERROR" in line.upper() for line in lines)
        return ok, lines

    def query(self, command, wait=1):
        port = self.find_at_port()
        if not port:
            return False, []
        return self._parse(self.send_at(port, command, wait), command)

    @staticmethod
    def _first_clean(lines):
        for line in lines:
            if "ERROR" not in line.upper() and not line.startswith("+"):
                return line
        return None

    # ---------- information ----------
    def identify(self):
        _, maker = self.query("AT+CGMI")
        _, model = self.query("AT+CGMM")
        parts = [self._first_clean(maker), self._first_clean(model)]
        parts = [p for p in parts if p]
        return " ".join(parts) if parts else None

    def imei(self):
        for command in ("AT+CGSN", "AT+GSN"):
            _, lines = self.query(command)
            for line in lines:
                match = re.search(r"\b(\d{15})\b", line)
                if match:
                    return match.group(1)
        return None

    def imsi(self):
        _, lines = self.query("AT+CIMI")
        for line in lines:
            match = re.search(r"\b(\d{14,15})\b", line)
            if match:
                return match.group(1)
        return None

    def sim_state(self):
        """None if the modem gave no usable answer."""
        _, lines = self.query("AT+CPIN?", 2)
        text = " ".join(lines).upper()

        if "+CPIN:" in text:
            value = text.split("+CPIN:", 1)[1].strip()
            if value.startswith("READY"):
                return {"inserted": True, "ready": True, "detail": "READY"}
            return {"inserted": True, "ready": False, "detail": value}

        if "CME ERROR" in text or "ERROR" in text:
            if "CME ERROR: 10" in text or "NOT INSERTED" in text:
                return {"inserted": False, "ready": False,
                        "detail": "SIM not inserted"}
            return {"inserted": None, "ready": False, "detail": text}

        return None

    def registration(self):
        best = None
        for command, tag in (
            ("AT+CEREG?", "CEREG"),
            ("AT+CGREG?", "CGREG"),
            ("AT+CREG?", "CREG"),
        ):
            _, lines = self.query(command)
            for line in lines:
                match = re.search(
                    r"\+" + tag + r":\s*\d+\s*,\s*(\d+)", line
                )
                if match:
                    stat = int(match.group(1))
                    if stat in (1, 5):
                        return stat, REG_TEXT[stat]
                    if best is None:
                        best = (stat, REG_TEXT.get(stat, "Unknown"))
        return best

    def operator(self):
        _, lines = self.query("AT+COPS?")
        for line in lines:
            match = re.search(r'"([^"]+)"', line)
            if match:
                return match.group(1)
        return None

    def signal(self):
        _, lines = self.query("AT+CSQ")
        for line in lines:
            match = re.search(r"\+CSQ:\s*(\d+)\s*,", line)
            if match:
                value = int(match.group(1))
                if value == 99:
                    return None
                return f"{-113 + 2 * value} dBm (CSQ {value}/31)"
        return None