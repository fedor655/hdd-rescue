#!/bin/bash
# Read missing FAT32 folder clusters in rounds until no new ones appear.
# Each round: fat32/fatparse.py walks the tree -> new folder clusters -> mkjob.py job -> wait for readdisk.py.
# Needs the readdisk.py server running. Run from Git Bash.
# Usage: dirloop.sh [first_job_number] [last_job_number]
# Env: RESCUE_DIR - Git Bash path of the folder with toshiba.img, toshiba.map and jobs (default /e/toshiba_rescue)
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
D=${RESCUE_DIR:-/e/toshiba_rescue}
DW=$(cygpath -w "$D")
J=$D/jobs
OUTD=$D/analysis/fat
WORK=$D/analysis/dirloop
mkdir -p "$OUTD" "$WORK"
seen=$WORK/dirs_seen.txt
touch "$seen"
parse() {
  python -I -X utf8 "$(cygpath -w "$ROOT/fat32/fatparse.py")" "$DW\\toshiba.img" "$DW\\toshiba.map" \
    "$(cygpath -w "$OUTD")" > "$WORK/fatparse_last.txt" 2>&1
}
for it in $(seq "${1:-3}" "${2:-14}"); do
  parse || { echo "fatparse failed:"; tail -5 "$WORK/fatparse_last.txt"; exit 1; }
  awk -F'\t' 'NR>1{print $1}' "$OUTD/need_dirs.tsv" | sort -u > "$WORK/need_now.txt"
  sort -u "$seen" -o "$seen"
  comm -23 "$WORK/need_now.txt" "$seen" > "$WORK/need_new.txt"
  n=$(wc -l < "$WORK/need_new.txt")
  echo "$(date +%T) round $it: $(grep -m1 'folders walked' "$WORK/fatparse_last.txt") | new: $n"
  [ "$n" -eq 0 ] && { echo "converged: no new folder clusters to read"; break; }
  # one 32 KiB cluster per folder cluster (cluster size of this volume)
  awk -F'\t' 'NR==FNR{want[$1]=1; next} FNR>1 && ($1 in want){print $2"\t32768\t"$3}' \
    "$WORK/need_new.txt" "$OUTD/need_dirs.tsv" > "$WORK/dirs_round.tsv"
  name=$(printf '%03d-dirs.json' "$it")
  python -I "$(cygpath -w "$HERE/mkjob.py")" "$(cygpath -w "$WORK/dirs_round.tsv")" "$(cygpath -w "$WORK/$name")" \
    --gap 1048576 --trim-errors 25 --max-errors 60 --job-max-errors 90 --label d
  cat "$WORK/need_new.txt" >> "$seen"
  cp "$WORK/$name" "$J/$name.tmp" && mv "$J/$name.tmp" "$J/$name"
  for i in $(seq 1 720); do [ -f "$J/$name.done" ] && break; sleep 5; done
  res=$(cat "$J/$name.result.txt" 2>/dev/null)
  echo "   $name: $res"
  case "$res" in *"DEVICE GONE"*|*"very slow"*|*"stop requested"*|"") echo "stopping the rounds"; break ;; esac
done
parse
echo "=== final walk:"
sed -n '1,40p' "$WORK/fatparse_last.txt"
