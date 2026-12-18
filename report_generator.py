import os
from datetime import datetime


class ReportGenerator:

    def __init__(self, report_directory):
        self.report_directory = report_directory

    def generate_report(self, hostname, operation, upload_status,
                        verification_status, update_status):
        os.makedirs(self.report_directory, exist_ok=True)

        now = datetime.now()
        safe_host = hostname.replace(":", "_").replace("/", "_")
        filename = f"report_{safe_host}_{now.strftime('%Y%m%d_%H%M%S')}.txt"
        path = os.path.join(self.report_directory, filename)

        lines = [
            "========================================",
            "        FIRMWARE MANAGEMENT REPORT",
            "========================================",
            f"Date/Time    : {now.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Device IP    : {hostname}",
            f"Operation    : {operation}",
            f"Upload       : {upload_status}",
            f"Verification : {verification_status}",
            f"Update       : {update_status}",
            "========================================",
        ]

        with open(path, "w", encoding="utf-8") as file:
            file.write("\n".join(lines) + "\n")

        print("[SUCCESS] Report saved:", path)
        return path