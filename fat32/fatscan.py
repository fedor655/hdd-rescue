#!/usr/bin/env python3
"""Find FAT32 directory clusters in the rescued parts of a ddrescue image (read-only).

A FAT directory's first cluster starts with the '.' and '..' entries. Every 512-byte-aligned
sector of the rescued areas is checked for that signature; the entries that follow (up to 64 KiB,
the end-of-directory marker, or the start of another directory) are parsed. No disk access.
Writes dirs.tsv and entries.tsv to the output folder.
Usage: python fatscan.py <image> <mapfile> <out_dir> [max_bytes_to_scan]
"""
import os
import struct
import sys
import time

IMG, MAP, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
MAXB = int(float(sys.argv[4])) if len(sys.argv) > 4 else None
CHUNK = 32 << 20
SPAN = 64 << 10
DOT = b'.' + b' ' * 10
DOTDOT = b'..' + b' ' * 9


def read_map(path):
    rows, first = [], True
    with open(path, encoding='ascii', errors='replace') as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith('#'):
                continue
            if first:  # current_pos current_status [current_pass]
                first = False
                continue
            p = s.split()
            rows.append((int(p[0], 0), int(p[1], 0), p[2]))
    return rows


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


def clean(s):
    return s.replace('\t', ' ').replace('\r', ' ').replace('\n', ' ')


def parse_dir(buf, dir_off, out):
    parts, n = [], 0
    for eo in range(0, len(buf) - 31, 32):
        e = buf[eo:eo + 32]
        b0, attr = e[0], e[11]
        if b0 == 0:
            break  # end-of-directory marker
        if attr == 0x0F:  # long-name part
            text = (e[1:11] + e[14:26] + e[28:32]).decode('utf-16-le', 'replace').split('\x00')[0]
            if b0 != 0xE5 and b0 & 0x40:
                parts = []
            parts.append((text, e[13]))
            continue
        if eo > 0 and e[:11] == DOT and attr & 0x10:
            break  # another directory starts here
        if attr & 0xC0:
            parts = []
            continue
        deleted = int(b0 == 0xE5)
        short = name83(e[:11])
        if deleted:
            short = '?' + short[1:]
        long_name = ''
        if parts:
            ck = checksum83(e[:11])
            if deleted or all(p[1] == ck for p in parts):
                long_name = ''.join(p[0] for p in reversed(parts))
        parts = []
        hi, = struct.unpack_from('<H', e, 20)
        mtime, mdate, lo = struct.unpack_from('<HHH', e, 22)
        size, = struct.unpack_from('<I', e, 28)
        kind = 'VOL' if (attr & 0x08 and not attr & 0x10) else f'{attr:02x}'
        out.write(f'{dir_off}\t{eo}\t{deleted}\t{kind}\t{size}\t{(hi << 16) | lo}\t'
                  f'{1980 + (mdate >> 9):04d}-{(mdate >> 5) & 15:02d}-{mdate & 31:02d}\t'
                  f'{mtime >> 11:02d}:{(mtime >> 5) & 63:02d}\t{clean(short)}\t{clean(long_name)}\n')
        n += 1
    return n


def main():
    os.makedirs(OUT, exist_ok=True)
    resc = [(p, s) for p, s, st in read_map(MAP) if st == '+']
    total = sum(s for _, s in resc)
    if MAXB:
        total = min(total, MAXB)
    print(f'rescued areas: {len(resc)}, scanning {total / 1e9:.2f} GB', flush=True)
    t0, done, ndirs, nents, nxt = time.time(), 0, 0, 0, 0
    with open(IMG, 'rb', buffering=0) as f, open(IMG, 'rb') as g, \
            open(os.path.join(OUT, 'dirs.tsv'), 'w', encoding='utf-8', newline='\n') as dout, \
            open(os.path.join(OUT, 'entries.tsv'), 'w', encoding='utf-8', newline='\n') as eout:
        dout.write('dir_off\town_cluster\tparent_cluster\tdot_attr\n')
        eout.write('dir_off\tentry_off\tdeleted\tattr\tsize\tfirst_cluster\tmdate\tmtime\tshort\tlong\n')
        for pos, size in resc:
            off, end = pos, pos + size
            while off < end and (MAXB is None or done < MAXB):
                n = min(CHUNK, end - off)
                f.seek(off)
                buf = f.read(n)
                i = buf.find(DOT)
                while i != -1:
                    a = off + i
                    if (a & 511) == 0 and i + 64 <= len(buf) and (buf[i + 11] & 0xD8) == 0x10 \
                            and buf[i + 32:i + 43] == DOTDOT and (buf[i + 43] & 0xD8) == 0x10:
                        own = (struct.unpack_from('<H', buf, i + 20)[0] << 16) | struct.unpack_from('<H', buf, i + 26)[0]
                        par = (struct.unpack_from('<H', buf, i + 52)[0] << 16) | struct.unpack_from('<H', buf, i + 58)[0]
                        if i + SPAN <= len(buf):
                            d = buf[i:i + SPAN]
                        else:
                            g.seek(a)
                            d = g.read(SPAN)
                        dout.write(f'{a}\t{own}\t{par}\t{buf[i + 11]:02x}\n')
                        nents += parse_dir(d, a, eout)
                        ndirs += 1
                    i = buf.find(DOT, i + 1)
                off += n
                done += n
                if done >= nxt:
                    el = time.time() - t0
                    print(f'{time.strftime("%H:%M:%S")} {done / 1e9:6.1f}/{total / 1e9:.1f} GB '
                          f'{done / 1e6 / max(el, 1e-9):5.0f} MB/s dirs={ndirs} entries={nents}', flush=True)
                    nxt += 5_000_000_000
    print(f'done: {done / 1e9:.2f} GB in {time.time() - t0:.0f} s, directories {ndirs}, entries {nents}', flush=True)


main()
