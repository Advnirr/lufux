#!/bin/bash
# run.sh <disk.img> <label> [shot seconds...]  - boot in OVMF, screenshot repeatedly
D="$(dirname "$0")"; IMG="$1"; LABEL="$2"; shift 2; TIMES="${*:-20 40 70 110}"
OVMF_CODE=""
OVMF_VARS=""
for d in /usr/share/edk2/x64 /usr/share/OVMF /usr/share/edk2/ovmf; do
    for suf in .4m.fd _4M.fd .fd; do
        if [ -r "$d/OVMF_CODE$suf" ] && [ -r "$d/OVMF_VARS$suf" ]; then
            OVMF_CODE="$d/OVMF_CODE$suf"
            OVMF_VARS="$d/OVMF_VARS$suf"
            break 2
        fi
    done
done
if [ -z "$OVMF_CODE" ]; then
    echo "OVMF firmware not found under /usr/share/edk2/x64, /usr/share/OVMF, or /usr/share/edk2/ovmf" >&2
    exit 1
fi
cp -f "$OVMF_VARS" "$D/vars_$LABEL.fd"
rm -f "/tmp/lufux-mon-$LABEL.sock" "$D/shot_$LABEL"_*.ppm
qemu-system-x86_64 -machine q35 -m 2048 -accel tcg \
  -drive if=pflash,format=raw,readonly=on,file="$OVMF_CODE" \
  -drive if=pflash,format=raw,file="$D/vars_$LABEL.fd" \
  -drive file="$IMG",format=raw,if=none,id=d0 -device ide-hd,drive=d0 \
  -display none -monitor "unix:/tmp/lufux-mon-$LABEL.sock,server,nowait" \
  -serial "file:$D/serial_$LABEL.log" -no-reboot &
QPID=$!
python3 - "/tmp/lufux-mon-$LABEL.sock" "$D/shot_$LABEL" $TIMES <<'PY'
import socket, sys, time
sock, base, times = sys.argv[1], sys.argv[2], [float(x) for x in sys.argv[3:]]
time.sleep(3); s = socket.socket(socket.AF_UNIX); s.connect(sock); time.sleep(0.5); s.recv(65536)
prev = 3.0
for t in times:
    time.sleep(max(0, t - prev)); prev = t
    try:
        s.sendall(f"screendump {base}_{int(t)}.ppm\n".encode())
    except OSError:
        break
    time.sleep(1.5)
s.close()
PY
kill "$QPID" 2>/dev/null || true; wait "$QPID" 2>/dev/null || true
for p in "$D/shot_$LABEL"_*.ppm; do [ -e "$p" ] || continue; magick "$p" "${p%.ppm}.png" 2>/dev/null; rm -f "$p"; done
magick montage "$D/shot_$LABEL"_*.png -tile 2x -geometry +4+4 -label '%f' "$D/mont_$LABEL.png" 2>/dev/null
echo "montage: $D/mont_$LABEL.png"
