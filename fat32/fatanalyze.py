#!/usr/bin/env python3
"""Turn fatscan.py output into a FAT32 picture: geometry, folder tree, per-file rescue coverage.
Read-only: only dirs.tsv, entries.tsv and the ddrescue mapfile are read.
Coverage assumes a file is contiguous from its first cluster (true for most files on FAT32;
the real chains come later from the FAT itself).
Usage: python fatanalyze.py <analysis_dir> <mapfile>
"""
import bisect
import collections
import os
import sys

AD, MAP = sys.argv[1], sys.argv[2]
PART = 63 * 512            # partition start (MBR entry: LBA 63)
PART_SECT = 1465144002     # partition length in sectors (MBR entry)
OK83 = set(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789!#$%&'()-@^_`{}~ .")
STRONG = ['wallet', 'bitcoin', 'electrum', 'multibit', 'armory', 'blockchain', 'satoshi', 'mnemonic',
          'privkey', 'litecoin', 'ethereum', 'dogecoin', 'cgminer', 'bfgminer', 'guiminer', 'poclbm',
          'mycelium', 'exodus', 'coinbase', 'кошел', 'биткоин', 'биткойн', 'blk0001', 'bitcoin.conf']
MEDIUM = ['seed', 'btc', 'crypto', 'крипт', 'ключ', 'пароль', 'password', 'passwd', 'private', 'secret']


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


def gb(n):
    return f'{n / 1e9:.2f} GB' if n >= 1e8 else f'{n / 1e6:.1f} MB'


def main():
    rows = read_map(MAP)
    resc = [(p, p + s) for p, s, st in rows if st == '+']
    starts = [a for a, _ in resc]

    def covered(a, b):
        if b <= a:
            return 0
        i = max(bisect.bisect_right(starts, a) - 1, 0)
        tot = 0
        while i < len(resc) and resc[i][0] < b:
            lo, hi = max(a, resc[i][0]), min(b, resc[i][1])
            if hi > lo:
                tot += hi - lo
            i += 1
        return tot

    dirs = []
    with open(os.path.join(AD, 'dirs.tsv'), encoding='utf-8') as f:
        next(f)
        for line in f:
            off, own, par, _ = line.rstrip('\n').split('\t')
            dirs.append((int(off), int(own), int(par)))
    votes = collections.Counter()
    for off, own, _ in dirs:
        if own >= 2:
            for k in range(8):
                cs = 512 << k
                ds = off - (own - 2) * cs
                if ds > PART:
                    votes[(cs, ds)] += 1
    (cs, ds), nv = votes.most_common(1)[0]
    spc, S = cs // 512, (ds - PART) // 512
    ncl = (PART_SECT - S) // spc
    maxcl = ncl + 1
    print(f'directory clusters found: {len(dirs)}')
    print(f'GEOMETRY: cluster {cs} B, data region (cluster 2) at byte {ds}; {nv} directories agree')
    resv = 32
    fsz = (S - resv) // 2
    need = -(-(ncl + 2) * 4 // 512)
    f1 = PART + resv * 512
    f2 = f1 + fsz * 512
    print(f'  assuming 32 reserved sectors: FAT size {fsz} sectors ({fsz * 512 / 1e6:.1f} MB), clusters {ncl}, '
          f'minimum FAT size {need} -> {"consistent" if (S - resv) % 2 == 0 and 0 <= fsz - need < 64 else "CHECK"}')
    print(f'  reserved {PART}-{f1}, FAT1 {f1}-{f2}, FAT2 {f2}-{f2 + fsz * 512}, data from {ds}')
    for nm, a, b in (('reserved', PART, f1), ('FAT1', f1, f2), ('FAT2', f2, ds), ('data in first GiB', ds, 1 << 30)):
        print(f'    {nm}: rescued {covered(a, b) / max(b - a, 1) * 100:.1f}%')

    good, foreign = {}, 0
    for off, own, par in dirs:
        if own >= 2 and off == ds + (own - 2) * cs:
            good[off] = (own, par)
        else:
            foreign += 1
    print(f'directories at their proper place: {len(good)}; copies inside files (ignored): {foreign}')

    ents = collections.defaultdict(list)
    with open(os.path.join(AD, 'entries.tsv'), encoding='utf-8') as f:
        next(f)
        for line in f:
            p = line.rstrip('\n').split('\t')
            if len(p) < 10:
                continue
            d_off = int(p[0])
            if d_off in good:
                ents[d_off].append((int(p[1]), int(p[2]), p[3], int(p[4]), int(p[5]), p[6], p[7], p[8], p[9]))

    def ok(e):
        eo, dl, at, size, fc, md, mt, short, lng = e
        if at == 'VOL':
            return True
        a = int(at, 16)
        if a & 0xC0:
            return False
        if short in ('.', '..'):
            return True
        raw = short.encode('cp866', 'replace')
        if dl:
            raw = raw[1:]
        if not raw or any(c not in OK83 and c < 0x80 for c in raw):
            return False
        if (a & 0x10 or size) and not 2 <= fc <= maxcl:
            return False
        y, mo, d = int(md[:4]), int(md[5:7]), int(md[8:10])
        return md == '1980-00-00' or (1980 <= y <= 2027 and 1 <= mo <= 12 and 1 <= d <= 31)

    by_cl = {own: (off, par) for off, (own, par) in good.items()}
    names = collections.defaultdict(list)
    clean, spec = {}, 0
    for off, lst in ents.items():
        keep = [e for e in lst if e[0] < cs and ok(e)]
        rest = [e for e in lst if e[0] >= cs]
        if rest and all(ok(e) for e in rest):
            keep += rest
            spec += len(rest)
        clean[off] = keep
        own = good[off][0]
        for eo, dl, at, size, fc, md, mt, short, lng in keep:
            if at != 'VOL' and int(at, 16) & 0x10 and short not in ('.', '..'):
                names[fc].append((dl, own, lng or short))

    memo = {}

    def dpath(c, depth=0):
        if c in (0, 2):
            return ''
        if c in memo:
            return memo[c]
        if depth > 60:
            return '/[loop]'
        par = by_cl[c][1] if c in by_cl else None
        cand = names.get(c, [])
        m = sorted([x for x in cand if par is None or x[1] == par] or cand, key=lambda x: x[0])
        if m:
            nm = m[0][2] + (' [удалена]' if m[0][0] else '')
            ppar = par if par is not None else m[0][1]
        else:
            nm, ppar = f'[папка@{c}]', (par if par is not None else 0)
        memo[c] = dpath(ppar, depth + 1) + '/' + nm
        return memo[c]

    files = []
    for off, lst in clean.items():
        own, par = good[off]
        base = dpath(own)
        for eo, dl, at, size, fc, md, mt, short, lng in lst:
            if at == 'VOL' or int(at, 16) & 0x10:
                continue
            st = ds + (fc - 2) * cs if fc >= 2 else None
            cov = (covered(st, st + size) / size) if (st is not None and size) else (1.0 if size == 0 else 0.0)
            files.append((dl, base + '/' + (lng or short), size, md, mt, fc, cov, int(eo >= cs)))
    with open(os.path.join(AD, 'files.tsv'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('deleted\tpath\tsize\tmdate\tmtime\tfirst_cluster\trescued_pct\tfrom_next_cluster\n')
        for r in sorted(files, key=lambda r: r[1]):
            f.write(f'{r[0]}\t{r[1]}\t{r[2]}\t{r[3]}\t{r[4]}\t{r[5]}\t{r[6] * 100:.1f}\t{r[7]}\n')
    print(f'entries from a following cluster (contiguity guess): {spec}')

    for label, sel in (('LIVE files', 0), ('DELETED files', 1)):
        fl = [r for r in files if r[0] == sel]
        tot = sum(r[2] for r in fl)
        cb = sum(r[2] * r[6] for r in fl)
        full = sum(1 for r in fl if r[6] >= 0.9999)
        none_ = sum(1 for r in fl if r[6] <= 0.0001)
        print(f'{label}: {len(fl)} files, {gb(tot)}; bytes rescued {gb(cb)} ({cb / max(tot, 1) * 100:.1f}%); '
              f'complete {full}, partial {len(fl) - full - none_}, nothing yet {none_}')

    live = [r for r in files if r[0] == 0]
    groups = collections.defaultdict(lambda: [0, 0, 0.0, set(), collections.Counter(), set()])
    for dl, path, size, md, mt, fc, cov, sp in live:
        parts = path.split('/')
        g = groups[parts[1] if len(parts) > 2 else '(корень)']
        g[0] += 1
        g[1] += size
        g[2] += size * cov
        if md[:4] != '1980':
            g[3].add(md[:4])
        ext = path.rsplit('.', 1)[-1].lower() if '.' in parts[-1] else '-'
        g[4][ext] += size
        if len(parts) > 3:
            g[5].add(parts[2])
    print('\nTOP-LEVEL FOLDERS (names of top folders live in the root directory, not read yet):')
    for k, (n, size, cb, years, exts, subs) in sorted(groups.items(), key=lambda kv: -kv[1][1])[:40]:
        yr = f'{min(years)}-{max(years)}' if years else '?'
        ex = ', '.join(f'{e} {gb(s)}' for e, s in exts.most_common(4))
        sb = '; '.join(sorted(subs)[:6])
        print(f'  {k}: {n} files, {gb(size)}, rescued {cb / max(size, 1) * 100:.0f}%, years {yr} | {ex}'
              + (f' | subfolders: {sb}' if sb else ''))

    exts = collections.defaultdict(lambda: [0, 0, 0.0])
    for dl, path, size, md, mt, fc, cov, sp in live:
        last = path.rsplit('/', 1)[-1]
        e = last.rsplit('.', 1)[-1].lower() if '.' in last else '-'
        exts[e][0] += 1
        exts[e][1] += size
        exts[e][2] += size * cov
    print('\nBY TYPE (live files):')
    for e, (n, size, cb) in sorted(exts.items(), key=lambda kv: -kv[1][1])[:18]:
        print(f'  .{e}: {n} files, {gb(size)}, rescued {cb / max(size, 1) * 100:.0f}%')

    print('\nNAME MATCHES (wallet-related):')
    shown = 0
    for kw_list, cap in ((STRONG, 80), (MEDIUM, 25)):
        hits = [r for r in files if any(k in r[1].lower() for k in kw_list)]
        for dl, path, size, md, mt, fc, cov, sp in sorted(hits, key=lambda r: r[1])[:cap]:
            print(f'  {"DEL " if dl else ""}{path} | {size} B | {md} | rescued {cov * 100:.0f}%')
            shown += 1
        if len(hits) > cap:
            print(f'  ... and {len(hits) - cap} more')
    dir_hits = sorted({p for c, lst in names.items() for (dl, pc, nm) in lst
                       for p in [dpath(c)] if any(k in nm.lower() for k in STRONG)})
    for p in dir_hits[:30]:
        print(f'  FOLDER {p}')
    if not shown and not dir_hits:
        print('  none in the folders found so far')


main()
