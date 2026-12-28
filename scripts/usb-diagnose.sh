#!/usr/bin/env bash
# Diagnostic non destructif du disque USB.
# Usage : sudo bash scripts/usb-diagnose.sh [/dev/sda]
# Ne formate rien, ne répare rien : lecture seule.

set -uo pipefail

DEV="${1:-/dev/sda}"
OUT="/home/doni/Documents/Servers/Jellyfin/usb-diagnose-$(date +%Y%m%d-%H%M%S).txt"

if [[ $EUID -ne 0 ]]; then
    echo "Lance avec sudo : sudo bash \"$0\" \"$DEV\"" >&2
    exit 1
fi

if [[ ! -b "$DEV" ]]; then
    echo "Ce n'est pas un block device : $DEV" >&2
    exit 1
fi

{
    echo "=== date ==="
    date
    echo
    echo "=== lsblk ==="
    lsblk -o NAME,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINTS,MODEL,SERIAL,TRAN
    echo
    echo "=== parted ($DEV) ==="
    parted "$DEV" unit s print || true
    echo
    echo "=== fdisk ($DEV) ==="
    fdisk -l "$DEV" || true
    echo
    echo "=== blkid ==="
    blkid -p "$DEV" || true
    for part in "${DEV}"[0-9]*; do
        [[ -b "$part" ]] || continue
        echo "--- $part ---"
        blkid -p "$part" || true
    done
    echo
    echo "=== file -s ==="
    file -s "$DEV" || true
    for part in "${DEV}"[0-9]*; do
        [[ -b "$part" ]] || continue
        echo "--- $part ---"
        file -s "$part" || true
    done
    echo
    echo "=== smartctl ==="
    if command -v smartctl >/dev/null 2>&1; then
        smartctl -a "$DEV" || true
    else
        echo "smartctl absent : sudo apt install smartmontools"
    fi
    echo
    echo "=== dmesg (USB / disque) ==="
    dmesg | grep -iE 'usb|sd[a-z]|uas|error|reset' | tail -100 || true
    echo
    echo "=== testdisk ==="
    if command -v testdisk >/dev/null 2>&1; then
        echo "testdisk présent"
    else
        echo "testdisk absent : sudo apt install testdisk"
    fi
} 2>&1 | tee "$OUT"

echo
echo "Rapport enregistré : $OUT"
echo "Ne formate rien avant d'avoir décidé si les données sont importantes."
