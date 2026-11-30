#!/usr/bin/env python3
"""Write a mapfile whose rescued ('+') areas are only the rescued parts of the free clusters,
so walletscan.py can search just the free space. Usage: python freemap.py <mapfile> <free_ranges.tsv> <out_map>"""
import bisect
import sys

MAP, FREE, OUT = sys.argv[1:4]
rows, first = [], True
for line in open(MAP, encoding='ascii'):
    s = line.strip()
    if not s or s.startswith('#'):
        continue
    if first:
        first = False
        continue
    p = s.split()
    rows.append((int(p[0], 0), int(p[1], 0), p[2]))
resc = [(p, p + n) for p, n, st in rows if st == '+']
starts = [a for a, _ in resc]
parts = []
for line in open(FREE, encoding='utf-8'):
    f = line.split('\t')
    if not f[0].isdigit():
        continue
    a, b = int(f[0]), int(f[0]) + int(f[1])
    i = max(bisect.bisect_right(starts, a) - 1, 0)
    while i < len(resc) and resc[i][0] < b:
        lo, hi = max(a, resc[i][0]), min(b, resc[i][1])
        if hi > lo:
            parts.append((lo, hi))
        i += 1
parts.sort()
with open(OUT, 'w', encoding='ascii', newline='\n') as o:
    o.write('# free-space-only view of the rescue map\n0x0 + 1\n')
    pos = 0
    for lo, hi in parts:
        if lo > pos:
            o.write(f'{pos:#x} {lo - pos:#x} ?\n')
        o.write(f'{lo:#x} {hi - lo:#x} +\n')
        pos = hi
print(f'{len(parts)} free rescued pieces, {sum(h - l for l, h in parts) / 1e9:.2f} GB')
