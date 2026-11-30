#!/usr/bin/env python3
"""FAT32 walk over the rescued image using the real FAT (read-only on the image).

Merges FAT1/FAT2 (whichever copy is rescued per sector), walks the folder tree from the root,
follows each file's cluster chain and reports what is rescued, what is missing, and which folder
clusters still have to be read from the disk. Where a FAT sector is missing, a file is assumed
to continue contiguously (marked 'guessed'); folders are never guessed.
Writes files.tsv, need_dirs.tsv and plan_*.txt (byte ranges) into the output folder.
Usage: python fatparse.py <image> <mapfile> <out_dir>
"""
import bisect
import collections
import os
import struct
import sys

import numpy as np

IMG, MAP, OUT = sys.argv[1:4]
PART = 63 * 512
RESV, FSZ, CS = 32, 178807, 32768
FAT1 = PART + RESV * 512
FAT2 = FAT1 + FSZ * 512
DS = FAT2 + FSZ * 512
NCL = 22887286
MAXCL = NCL + 1
ROOT = 2
EOC, BADC = 0x0FFFFFF8, 0x0FFFFFF7
DOT = b'.' + b' ' * 10


def read_map(path):
    rows, first = [], True
    with open(path, encoding='ascii', errors='replace') as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith('#'):
                continue
            if first:
                first = False
                continue
            p = s.split()
            rows.append((int(p[0], 0), int(p[1], 0), p[2]))
    return rows


MAPROWS = read_map(MAP)
RESC = [(p, p + s) for p, s, st in MAPROWS if st == '+']
STARTS = [a for a, _ in RESC]
UNTRIED = [(p, p + s) for p, s, st in MAPROWS if st == '?']
USTARTS = [a for a, _ in UNTRIED]


def _cov(lst, starts, a, b):
    if b <= a:
        return 0
    i = max(bisect.bisect_right(starts, a) - 1, 0)
    tot = 0
    while i < len(lst) and lst[i][0] < b:
        lo, hi = max(a, lst[i][0]), min(b, lst[i][1])
        if hi > lo:
            tot += hi - lo
        i += 1
    return tot


def covered(a, b):
    return _cov(RESC, STARTS, a, b)


def untried(a, b):
    return _cov(UNTRIED, USTARTS, a, b)


def gb(n):
    return f'{n / 1e9:.2f} GB' if n >= 1e8 else f'{n / 1e6:.1f} MB'


def load_fat(img, off):
    img.seek(off)
    raw = img.read(FSZ * 512)
    raw += b'\0' * (FSZ * 512 - len(raw))
    return np.frombuffer(raw, dtype='<u4') & 0x0FFFFFFF


def sector_mask(off):
    m = np.zeros(FSZ, dtype=bool)
    end = off + FSZ * 512
    i = max(bisect.bisect_right(STARTS, off) - 1, 0)
    while i < len(RESC) and RESC[i][0] < end:
        a, z = max(RESC[i][0], off), min(RESC[i][1], end)
        if z > a:
            m[-(-(a - off) // 512):(z - off) // 512] = True
        i += 1
    return m


def name83(raw):
    b = bytearray(raw)
    if b[0] == 0x05:
        b[0] = 0xE5
    base = bytes(b[:8]).rstrip(b' ').decode('cp866', 'replace')
    ext = bytes(b[8:11]).rstrip(b' ').decode('cp866', 'replace')
    return base + ('.' + ext if ext else '')


def checksum83(raw):
    s = 0
    for c in raw:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
    return s


def parse_entries(buf, parts):
    """Parse 32-byte entries; returns (entries, reached_end). parts carries LFN state across clusters."""
    out = []
    for eo in range(0, len(buf) - 31, 32):
        e = buf[eo:eo + 32]
        b0, attr = e[0], e[11]
        if b0 == 0:
            return out, True
        if attr == 0x0F:
            text = (e[1:11] + e[14:26] + e[28:32]).decode('utf-16-le', 'replace').split('\x00')[0]
            if b0 != 0xE5 and b0 & 0x40:
                parts.clear()
            parts.append((text, e[13]))
            continue
        if attr & 0xC0:
            parts.clear()
            continue
        deleted = b0 == 0xE5
        short = name83(e[:11])
        if deleted:
            short = '?' + short[1:]
        long_name = ''
        if parts:
            ck = checksum83(e[:11])
            if deleted or all(p[1] == ck for p in parts):
                long_name = ''.join(p[0] for p in reversed(parts))
        parts.clear()
        hi, = struct.unpack_from('<H', e, 20)
        mtime, mdate, lo = struct.unpack_from('<HHH', e, 22)
        size, = struct.unpack_from('<I', e, 28)
        md = f'{1980 + (mdate >> 9):04d}-{(mdate >> 5) & 15:02d}-{mdate & 31:02d}'
        out.append(dict(name=long_name or short, short=short, attr=attr, deleted=deleted,
                        size=size, fc=(hi << 16) | lo, mdate=md))
    return out, False


def main():
    os.makedirs(OUT, exist_ok=True)
    img = open(IMG, 'rb')
    f1, f2 = load_fat(img, FAT1), load_fat(img, FAT2)
    m1, m2 = sector_mask(FAT1), sector_mask(FAT2)
    k1, k2 = np.repeat(m1, 128), np.repeat(m2, 128)
    fat = np.where(k1, f1, f2)
    known = k1 | k2
    both = k1 & k2
    rng = slice(2, MAXCL + 1)
    print(f'FAT1 sectors rescued {m1.mean() * 100:.1f}%, FAT2 {m2.mean() * 100:.1f}%, '
          f'entries known {known[rng].mean() * 100:.2f}%')
    mism = int(np.count_nonzero((f1 != f2)[rng] & both[rng]))
    print(f'FAT1/FAT2 disagree on {mism} of {int(np.count_nonzero(both[rng]))} entries rescued in both')
    print(f'FAT media/eoc marks: {f1[0]:#x} {f1[1]:#x} | {f2[0]:#x} {f2[1]:#x}')
    fr = fat[rng]
    kn = known[rng]
    free = int(np.count_nonzero(kn & (fr == 0)))
    bad = int(np.count_nonzero(kn & (fr == BADC)))
    used = int(np.count_nonzero(kn)) - free - bad
    print(f'clusters: used {used} ({gb(used * CS)}), free {free} ({gb(free * CS)}), marked bad {bad}, '
          f'unknown {int(np.count_nonzero(~kn))} ({gb(int(np.count_nonzero(~kn)) * CS)})')

    def chain(first, nmax, guess):
        out, c, status = [], first, 'ok'
        while True:
            if not 2 <= c <= MAXCL:
                return out, 'bad-link'
            out.append(c)
            if len(out) >= nmax:
                return out, status
            if not known[c]:
                if not guess:
                    return out, 'fat-unknown'
                status, c = 'guessed', c + 1
                continue
            n = int(fat[c])
            if n >= EOC:
                return out, status
            if n in (0, 1, BADC):
                return out, 'broken'
            if len(out) > MAXCL:
                return out, 'loop'
            c = n

    def extents(cls, size):
        ex = []
        for c in cls:
            off = DS + (c - 2) * CS
            if ex and ex[-1][0] + ex[-1][1] == off:
                ex[-1][1] += CS
            else:
                ex.append([off, CS])
        rest = sum(n for _, n in ex) - size
        while ex and rest > 0:
            cut = min(rest, ex[-1][1])
            ex[-1][1] -= cut
            rest -= cut
            if ex[-1][1] == 0:
                ex.pop()
        return ex

    todo = collections.deque([(ROOT, '')])
    seen, need, files, deleted, dirinfo = set(), [], [], [], []
    label = ''
    while todo:
        cl, path = todo.popleft()
        if cl in seen:
            continue
        seen.add(cl)
        cls, st = chain(cl, 1 << 16, guess=False)
        entries, parts, missing, ended = [], [], 0, False
        for c in cls:
            off = DS + (c - 2) * CS
            cov = covered(off, off + CS)
            if cov == CS:
                img.seek(off)
                ents, ended = parse_entries(img.read(CS), parts)
                entries += ents
                if ended:
                    break
                continue
            if cov:  # partly rescued folder cluster: use every complete 512-byte sector
                img.seek(off)
                data = img.read(CS)
                for s in range(0, CS, 512):
                    if covered(off + s, off + s + 512) == 512:
                        ents, ended = parse_entries(data[s:s + 512], parts)
                        entries += ents
                        if ended:
                            break
                    else:
                        parts.clear()
                if ended:
                    break
            missing += 1
            parts.clear()
            if untried(off, off + CS):
                need.append((c, path or '/'))
        dirinfo.append((path or '/', cl, len(cls), st, missing))
        for e in entries:
            if e['short'] in ('.', '..'):
                continue
            if e['attr'] & 0x08 and not e['attr'] & 0x10:
                if not path:
                    label = e['name']
                continue
            p = f'{path}/{e["name"]}'
            if e['deleted']:
                deleted.append((p, e['size'], e['fc'], e['mdate'], bool(e['attr'] & 0x10)))
                continue
            if e['attr'] & 0x10:
                if 2 <= e['fc'] <= MAXCL:
                    todo.append((e['fc'], p))
                continue
            files.append((p, e['size'], e['fc'], e['mdate']))

    print(f'volume label: {label!r}; folders walked {len(seen)}, folder clusters still to read {len(need)}')
    rows, plan_missing = [], []
    for p, size, fc, md in files:
        if size == 0:
            rows.append((p, 0, fc, md, 0, 'empty', 1.0))
            continue
        cls, st = chain(fc, -(-size // CS), guess=True)
        ex = extents(cls, size)
        got = sum(covered(a, a + n) for a, n in ex)
        if sum(n for _, n in ex) < size and st == 'ok':
            st = 'short-chain'
        rows.append((p, size, fc, md, len(ex), st, got / size))
        for a, n in ex:
            if covered(a, a + n) < n:
                plan_missing.append((a, n, p))
    with open(os.path.join(OUT, 'files.tsv'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('path\tsize\tfirst_cluster\tmdate\textents\tchain\trescued_pct\n')
        for r in sorted(rows):
            f.write(f'{r[0]}\t{r[1]}\t{r[2]}\t{r[3]}\t{r[4]}\t{r[5]}\t{r[6] * 100:.1f}\n')
    with open(os.path.join(OUT, 'deleted.tsv'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('path\tsize\tfirst_cluster\tmdate\tis_dir\n')
        for r in sorted(deleted):
            f.write('\t'.join(map(str, r)) + '\n')
    with open(os.path.join(OUT, 'need_dirs.tsv'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('cluster\tbyte_offset\tfolder\n')
        for c, p in need:
            f.write(f'{c}\t{DS + (c - 2) * CS}\t{p}\n')
    with open(os.path.join(OUT, 'plan_missing_files.tsv'), 'w', encoding='utf-8', newline='\n') as f:
        for a, n, p in plan_missing:
            f.write(f'{a}\t{n}\t{p}\n')

    tot = sum(r[1] for r in rows)
    got = sum(r[1] * r[6] for r in rows)
    full = sum(1 for r in rows if r[6] >= 0.9999)
    none_ = sum(1 for r in rows if r[6] <= 0.0001)
    print(f'LIVE files: {len(rows)}, {gb(tot)}; rescued {gb(got)} ({got / max(tot, 1) * 100:.1f}%); '
          f'complete {full}, partial {len(rows) - full - none_}, nothing yet {none_}')
    print(f'chains: {dict(collections.Counter(r[5] for r in rows))}')
    print(f'DELETED entries: {len(deleted)} ({gb(sum(d[1] for d in deleted))})')

    top = collections.defaultdict(lambda: [0, 0, 0.0, set(), collections.Counter()])
    for p, size, fc, md, nex, st, cov in rows:
        parts = p.split('/')
        g = top[parts[1] if len(parts) > 2 else '(файлы в корне)']
        g[0] += 1
        g[1] += size
        g[2] += size * cov
        if md[:4] != '1980':
            g[3].add(md[:4])
        last = parts[-1]
        g[4][last.rsplit('.', 1)[-1].lower() if '.' in last else '-'] += size
    print('\nTOP-LEVEL FOLDERS:')
    for k, (n, size, cb, yrs, ex) in sorted(top.items(), key=lambda kv: -kv[1][1]):
        yr = f'{min(yrs)}-{max(yrs)}' if yrs else '?'
        print(f'  {k}: {n} files, {gb(size)}, rescued {cb / max(size, 1) * 100:.0f}%, years {yr} | '
              + ', '.join(f'{e} {gb(s)}' for e, s in ex.most_common(4)))


main()
