#!/bin/sh

FIRMWARE="$1"
MODE="$2"

echo "=================================="
echo " FIRMWARE FLASH PROCESS"
echo "=================================="

if [ -z "$FIRMWARE" ]; then
    echo "ERROR: Firmware path missing"
    exit 1
fi

if [ ! -f "$FIRMWARE" ]; then
    echo "ERROR: Firmware file not found"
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

echo "[1] Checking image format with sysupgrade..."
if ! sysupgrade $OPT -T "$FIRMWARE"; then
    echo "ERROR: Image rejected by sysupgrade. Nothing was written."
    exit 1
fi

echo "[2] Image accepted. Starting flash in background."
echo "    The router will reboot. Do not power it off."

nohup sh -c "sleep 2; sysupgrade $OPT -v '$FIRMWARE' > /tmp/sysupgrade.log 2>&1" >/dev/null 2>&1 &

exit 0