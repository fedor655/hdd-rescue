#!/usr/bin/env python3
"""How recoverable are deleted entries? (read-only on the image)

For each deleted entry from the root directory (and deleted.tsv): is its first cluster free in
the FAT now (old data may still be there) or allocated to something else (overwritten)? Windows
clears the high 16 bits of the first cluster when deleting on FAT32, so for small cluster numbers
all candidates hi<<16|lo are listed and checked, together with whether the candidate cluster is
already in the image and still looks like the start of that folder.
Usage: python deladv.py <image> <mapfile> <deleted.tsv>
"""
import sys

import numpy as np

sys.argv = sys.argv[:4]
IMG, MAP, DEL = sys.argv[1:4]
src = open(__file__.replace('deladv.py', 'fatparse.py'), encoding='utf-8').read().split('def main')[0]
sys.argv = ['fatparse', IMG, MAP, '.']
exec(src)  # geometry, map helpers, parse_entries

img = open(IMG, 'rb')
img.seek(FAT2)
fat = np.frombuffer(img.read(FSZ * 512), dtype='<u4') & 0x0FFFFFFF


def looks_like_dir(c):
    off = DS + (c - 2) * CS
    if covered(off, off + 64) < 64:
        return None
    img.seek(off)
    b = img.read(64)
    if b[:11] == DOT and b[11] & 0x10:
        own = (int.from_bytes(b[20:22], 'little') << 16) | int.from_bytes(b[26:28], 'little')
        return own
    return False


img.seek(DS)
root, _ = parse_entries(img.read(CS), [])
rows = [(f'/{e["name"]}', e['size'], e['fc'], e['mdate'], bool(e['attr'] & 0x10))
        for e in root if e['deleted'] and not e['name'].startswith(('?SI', 'MSI'))]
print('DELETED ROOT ENTRIES (folder or file, first cluster, state now):')
for p, size, fc, md, isdir in rows:
    if not isdir and size < 100_000:
        continue
    cands = [fc] if fc >= 65536 else [(h << 16) | fc for h in range(0, (MAXCL >> 16) + 1)]
    cands = [c for c in cands if 2 <= c <= MAXCL]
    free = [c for c in cands if fat[c] == 0]
    dirs = []
    for c in cands:
        r = looks_like_dir(c)
        if r == c:
            dirs.append(c)
    n = max(1, -(-size // CS)) if not isdir else 1
    note = ''
    if not isdir and fc >= 65536:
        span = fat[fc:fc + n]
        note = f', its {n} clusters now free: {int(np.count_nonzero(span == 0))}'
    print(f'  {"DIR " if isdir else "file"} {p} | {md} | first cluster {fc}'
          f'{" (high bits cleared, " + str(len(cands)) + " candidates)" if fc < 65536 else ""}'
          f' | free candidates {len(free)} | intact folder start found in image: {dirs or "no"}{note}')
