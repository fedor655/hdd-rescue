#!/bin/bash
# Night controller for the Toshiba image: one forward sweep, protected by a watchdog.
# Hyper-V passthrough retries an unreadable read forever (~10 s per attempt). The watchdog
# takes the device offline at the first failed attempt so the read returns an error, then
# ddrescue is restarted a skip-distance past the bad spot. Gaps are left for a later pass.
# Usage: night.sh <start_byte> [last_bad_byte] [max_bad_spots] [end_byte] [min_rate] [max_skip_MiB]
# Env DONE_FLAG=0 suppresses creating NIGHT_DONE at the end (used when chaining phases).
set -u
OUT=${OUT:-/mnt/e/toshiba_rescue}   # folder with the image and mapfile (env override)
SIZE=${SIZE:-750156374016}          # exact size of the source disk in bytes (env override)
START=${1:?start byte}
lastbad=${2:-0}
MAXEV=${3:-40}
END=${4:-$SIZE}
AMIN=${5:-5M}
MIB=1048576; SKIP0=$((64*MIB)); MAXSKIP=$(( ${6:-4096} * MIB )); SKIP=$SKIP0; ev=0
log(){ echo "$(date '+%F %T') $*" >> "$OUT/status.log"; }
dev(){ lsblk -b -dn -o NAME,SIZE | awk -v s="$SIZE" '$2==s{print $1}'; }
D=$(dev)
finish(){
  if [ -n "${D:-}" ] && [ -e "/sys/block/$D/device/state" ]; then echo offline > "/sys/block/$D/device/state"; fi
  log "CONTROLLER: $1"; [ "${DONE_FLAG:-1}" = 1 ] && touch "$OUT/NIGHT_DONE"; exit 0
}
[ -n "$D" ] && [ "$(printf '%s\n' "$D" | wc -l)" = 1 ] || finish "stopped - disk not found"
ST=/sys/block/$D/device/state
rm -f "$OUT/STOP"
log "CONTROLLER: start on /dev/$D, range $START-$END, max bad spots $MAXEV, min rate $AMIN"

while :; do
  [ "$START" -lt "$END" ] || finish "sweep reached the end of the range"
  echo running > "$ST"; blockdev --setra 0 "/dev/$D" 2>/dev/null
  dmesg -C
  log "SWEEP from $START ($((START/1000000)) MB), skip $((SKIP/MIB)) MiB, bad spots so far $ev"
  stdbuf -o0 -e0 ddrescue -d -n -J -c 2048 -a "$AMIN" --cpass=1 -i "$START" -s "$((END-START))" --mapfile-interval=30 \
    --log-events="$OUT/events.log" "/dev/$D" "$OUT/toshiba.img" "$OUT/toshiba.map" \
    > "$OUT/ddrescue_screen.log" 2>&1 &
  pid=$!; tripped=0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 2
    if [ -f "$OUT/STOP" ]; then
      rm -f "$OUT/STOP"; log "STOP requested"; kill -INT "$pid"; echo offline > "$ST"; wait "$pid"
      finish "stopped by STOP file"
    fi
    if [ "$tripped" = 0 ] && dmesg | grep -qE 'hv_storvsc.*cmd 0x(28|88) status:'; then
      tripped=1; log "WATCHDOG: read failed, taking device offline to abort the retry loop"
      echo offline > "$ST"
    fi
  done
  wait "$pid"; rc=$?
  if [ "$tripped" = 0 ]; then
    [ "$rc" -eq 0 ] && finish "sweep finished normally"
    [ -n "$(dev)" ] || finish "stopped - disk disappeared (ddrescue exit $rc)"
    finish "stopped - ddrescue exit $rc"
  fi
  ev=$((ev+1))
  bad=$(dmesg | grep -oE "I/O error, dev $D, sector [0-9]+" | awk '{print $NF}' | sort -n | tail -1)
  [ -n "$bad" ] || finish "stopped - could not determine the bad position"
  badb=$((bad*512))
  if [ "$lastbad" -gt 0 ] && [ $((badb - lastbad)) -le $((2*SKIP)) ]; then
    SKIP=$((SKIP*2)); [ "$SKIP" -gt "$MAXSKIP" ] && SKIP=$MAXSKIP
  else
    SKIP=$SKIP0
  fi
  lastbad=$badb
  NEW=$(( (badb/MIB + 1)*MIB + SKIP ))
  log "BAD SPOT #$ev at $badb ($((badb/1000000)) MB), next sweep from $NEW"
  [ "$NEW" -gt "$START" ] || finish "stopped - no forward progress (bad at $badb)"
  [ "$ev" -ge "$MAXEV" ] && finish "stopped - $ev bad spots tonight, rest left for the day"
  START=$NEW
done
