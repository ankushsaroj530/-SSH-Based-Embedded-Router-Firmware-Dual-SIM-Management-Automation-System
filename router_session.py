import socket

from modules.ssh_manager import SSHManager
from modules.file_transfer import FileTransfer
from modules.firmware_manager import FirmwareManager
from modules.reboot_manager import RebootManager
from modules.router_info import RouterInfo
from modules.health import HealthCheck
from modules.sim_auto import AutoSimManager, AutoImportantLogs


class Router:
    """One router: its own SSH connection and its own managers.

    Routers that share an IP are told apart by number: "Router 1
    (192.168.2.1)" and "Router 2 (192.168.2.1)".
    """

    def __init__(self, host, port, username, password, config,
                 index=1, total=1):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.config = config
        self.index = index
        self.total = total

        base = host if port == 22 else f"{host}:{port}"
        self.base = base
        self.label = f"Router {index} ({base})" if total > 1 else base
        self.report_host = (f"{host} (Router {index})" if total > 1
                            else host)

        # same-IP support (see modules/same_ip.py)
        self.shared = False
        self.addressed = True        # False while waiting for an address
        self.address = host          # where SSH really connects
        self.macs = set()
        self.mac = ""
        self.dev = None
        self.primary_cidr = None
        self.alias = None

        self.connected = False
        self.error = ""
        self.ready = False
        self.facts = None
        self.before = ""
        self.remote_path = ""
        self.fw = {}
        self.last_detect = None
        self.sim_result = None
        self.results = None

        self.ssh = SSHManager()

    def _build(self):
        self.transfer = FileTransfer(self.ssh)
        self.firmware = FirmwareManager(self.ssh, self.transfer)
        self.reboot = RebootManager(self.ssh)
        self.sim = AutoSimManager(self.ssh, self.config)
        self.sim.host = self.label
        self.info = RouterInfo(self.ssh, self.sim, self.host)
        self.sim.info = self.info
        self.logs = AutoImportantLogs(self.ssh, None)
        self.health = HealthCheck(self.ssh, self.sim, self.info, self.config)

    def connect(self):
        """Normal router (its own IP)."""
        try:
            socket.create_connection((self.address, self.port),
                                     timeout=6).close()
        except OSError as error:
            print(f"[FAIL] SSH port {self.port} is unreachable ({error}). "
                  "Check the WAN IP, port forwarding and firewall.")
            self.error = "port unreachable"
            return False

        if not self.ssh.connect(self.address, self.username, self.password,
                                self.port):
            self.error = "login failed"
            return False

        self._build()
        self.connected = True
        return True

    def attach(self, address):
        """Shared-IP router: log in on its own temporary address."""
        self.address = address
        if not self.ssh.connect(address, self.username, self.password,
                                self.port):
            self.error = "login failed on " + address
            return False
        if not hasattr(self, "firmware"):
            self._build()
        self.connected = True
        self.error = ""
        return True