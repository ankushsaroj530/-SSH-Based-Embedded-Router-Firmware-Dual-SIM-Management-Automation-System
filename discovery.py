import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor

MAX_SCAN_HOSTS = 1024
DEFAULT_PRESET = ["192.168.2.1", "192.168.16.254"]


def local_ipv4():
    """IPv4 addresses of this laptop (best effort)."""
    found = set()
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            found.add(ip)
    except OSError:
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("10.255.255.255", 1))
        found.add(sock.getsockname()[0])
        sock.close()
    except OSError:
        pass
    return sorted(ip for ip in found
                  if not ip.startswith(("127.", "169.254.")))


def in_local_subnet(host):
    """True if the laptop has an address in the same /24 (assumed mask)."""
    try:
        target = ipaddress.ip_address(host)
    except ValueError:
        return True  # a hostname, cannot tell
    for local in local_ipv4():
        if target in ipaddress.ip_network(local + "/24", strict=False):
            return True
    return False


def subnet_hint(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return ""
    if in_local_subnet(host):
        return ""
    parts = host.split(".")
    base = ".".join(parts[:3])
    mine = "101" if parts[3] == "100" else "100"
    return (f"Your laptop has no address in {base}.0/24. In an "
            f"Administrator cmd run:\n           netsh interface ip add "
            f'address "Ethernet" {base}.{mine} 255.255.255.0')


def probe(host, port=22, timeout=1.0):
    """Returns (reachable, ssh_banner)."""
    try:
        with socket.create_connection((host, int(port)),
                                      timeout=timeout) as sock:
            sock.settimeout(1.0)
            try:
                data = sock.recv(64).decode("ascii", "ignore").strip()
            except OSError:
                data = ""
            return True, (data.splitlines()[0] if data else "")
    except OSError:
        return False, ""


def expand(text):
    """'ip', 'a.b.c.d/24', 'a.b.c.d-e' or 'a.b.c.d-a.b.c.e' -> hosts."""
    hosts = []
    for item in re.split(r"[,\s;]+", text.strip()):
        if not item:
            continue
        if "/" in item:
            net = ipaddress.ip_network(item, strict=False)
            if net.num_addresses > MAX_SCAN_HOSTS + 2:
                raise ValueError(f"{item} is too large "
                                 f"(max {MAX_SCAN_HOSTS} addresses)")
            hosts += [str(h) for h in net.hosts()]
        elif "-" in item and item.replace("-", "").replace(".", "").isdigit():
            start_text, end_text = item.split("-", 1)
            start = ipaddress.ip_address(start_text)
            if "." in end_text:
                end = ipaddress.ip_address(end_text)
            else:
                end = ipaddress.ip_address(
                    ".".join(start_text.split(".")[:3] + [end_text]))
            count = int(end) - int(start) + 1
            if count < 1 or count > MAX_SCAN_HOSTS:
                raise ValueError(f"bad range '{item}'")
            hosts += [str(ipaddress.ip_address(i))
                      for i in range(int(start), int(end) + 1)]
        else:
            hosts.append(item)

    seen, unique = set(), []
    for host in hosts:
        if host not in seen:
            seen.add(host)
            unique.append(host)
    return unique


def scan(hosts, port=22, timeout=0.8):
    def one(host):
        ok, banner = probe(host, port, timeout)
        return host, ok, banner

    with ThreadPoolExecutor(max_workers=64) as pool:
        results = list(pool.map(one, hosts))
    return [{"host": h, "banner": b} for h, ok, b in results if ok]


def auto_detect(config, port, max_routers=6):
    """Returns a comma separated string of router addresses to test."""
    preset = list(config.get("scan_ips") or DEFAULT_PRESET)

    print("\nLaptop addresses :", ", ".join(local_ipv4()) or "unknown")
    print("Scanning preset  :", ", ".join(preset))

    found = {f["host"]: f for f in scan(preset, port, 1.5)}
    chosen = []
    for host in preset:
        if host in found:
            banner = found[host]["banner"] or "SSH open"
            print(f"  [FOUND] {host:<18}{banner}")
            chosen.append(host)
        else:
            print(f"  [none]  {host:<18}no SSH answer")
            hint = subnet_hint(host)
            if hint:
                print("          " + hint)

    extra = input("\nAlso scan another subnet or range? (Enter to skip; "
                  "e.g. 192.168.10.0/24 or 10.0.0.5-20): ").strip()
    if extra:
        try:
            hosts = [h for h in expand(extra) if h not in preset]
        except ValueError as error:
            print("[ERROR]", error)
            hosts = []

        if hosts:
            print(f"Scanning {len(hosts)} address(es)...")
            more = scan(hosts, port, 0.6)
            if not more:
                print("No SSH host answered.")
            else:
                print("\nFound (the password is NOT sent until you pick):")
                for number, item in enumerate(more, 1):
                    print(f"  {number}. {item['host']:<18}"
                          f"{item['banner'] or 'SSH open'}")
                pick = input("Add which? (numbers like 1,3, 'all', or "
                             "Enter for none): ").strip().lower()
                if pick == "all":
                    chosen += [m["host"] for m in more]
                elif pick:
                    for token in re.split(r"[,\s]+", pick):
                        if token.isdigit() and 1 <= int(token) <= len(more):
                            chosen.append(more[int(token) - 1]["host"])

    unique = list(dict.fromkeys(chosen))
    if len(unique) > max_routers:
        print(f"[WARN] {len(unique)} routers found, using the first "
              f"{max_routers}.")
        unique = unique[:max_routers]
    if not unique:
        print("[ERROR] No router found.")
    return ", ".join(unique)