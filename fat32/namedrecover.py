#!/usr/bin/env python3
"""Recover deleted files by name from old FAT folder clusters found in free space (read-only on the image).

Windows clears the high 16 bits of a deleted entry's first cluster, so every candidate hi<<16|lo is
tried, nearest to the folder's own cluster first; a candidate is accepted only if the data there
starts the way that file type must start (JPEG, PDF, Office, ...). The file is then copied assuming
it was stored contiguously, and marked 'intact' only if all its clusters are still free in the FAT
(not reused since) and present in the image. Deleted sub-folders are followed the same way.
Usage: python namedrecover.py <image> <mapfile> <found.tsv from freecarve> [more found.tsv ...] <out_dir>
"""
import bisect
import os
import re
import struct
import sys

import numpy as np

IMG, MAP = sys.argv[1], sys.argv[2]
FOUND, OUT = sys.argv[3:-1], sys.argv[-1]
DS, CS, FAT2, FSZ, MAXCL = 183147008, 32768, 91597824, 178807, 22887287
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


RESC = [(p, p + s) for p, s, st in read_map(MAP) if st == '+']
STARTS = [a for a, _ in RESC]


def covered(a, b):
    i = max(bisect.bisect_right(STARTS, a) - 1, 0)
    tot = 0
    while i < len(RESC) and RESC[i][0] < b:
        lo, hi = max(a, RESC[i][0]), min(b, RESC[i][1])
        if hi > lo:
            tot += hi - lo
        i += 1
    return tot


img = open(IMG, 'rb')
img.seek(FAT2)
FAT = np.frombuffer(img.read(FSZ * 512), dtype='<u4') & 0x0FFFFFFF


def off(c):
    return DS + (c - 2) * CS


def rd(pos, n):
    img.seek(pos)
    return img.read(n)


SIG = {
    ('jpg', 'jpeg'): [b'\xff\xd8\xff'], ('png',): [b'\x89PNG'], ('gif',): [b'GIF8'], ('bmp',): [b'BM'],
    ('tif', 'tiff', 'nef', 'cr2'): [b'II*\x00', b'MM\x00*'],
    ('doc', 'xls', 'ppt', 'msg', 'db', 'pps', 'vsd', 'pub', 'mdb'): [b'\xd0\xcf\x11\xe0'],
    ('docx', 'xlsx', 'pptx', 'zip', 'odt', 'ods', 'epub', 'jar', 'apk', 'cbz'): [b'PK\x03\x04'],
    ('pdf',): [b'%PDF'], ('rar', 'cbr'): [b'Rar!'], ('7z',): [b'7z\xbc\xaf'],
    ('djvu', 'djv'): [b'AT&TFORM'], ('rtf',): [b'{\\rtf'], ('avi', 'wav'): [b'RIFF'],
    ('mpg', 'mpeg', 'vob'): [b'\x00\x00\x01\xba'], ('exe', 'dll', 'msi_'): [b'MZ'], ('lnk',): [b'L\x00\x00\x00'],
    ('mp3',): [b'ID3', b'\xff\xfb', b'\xff\xf3', b'\xff\xf2'], ('fb2', 'xml', 'svg'): [b'<?xml', b'\xef\xbb\xbf<?xml'],
}
TEXT = {'txt', 'srt', 'ini', 'log', 'htm', 'html', 'csv', 'json', 'nfo', 'sub', 'cue', 'm3u', 'bat', 'cfg'}
MP4 = {'mp4', 'mov', '3gp', 'm4v', 'm4a', '3g2'}


def type_ok(ext, head):
    ext = ext.lower()
    for exts, sigs in SIG.items():
        if ext in exts:
            return any(head.startswith(s) for s in sigs)
    if ext in MP4:
        return head[4:8] in (b'ftyp', b'moov', b'mdat', b'wide', b'free', b'skip')
    if ext in TEXT:
        return sum(1 for c in head[:512] if 32 <= c < 127 or c in (9, 10, 13) or c >= 0xC0) > 450
    return None  # unknown type: cannot verify


def entries(buf):
    out, parts = [], []
    for eo in range(0, len(buf) - 31, 32):
        e = buf[eo:eo + 32]
        if e[0] == 0:
            break
        if e[11] == 0x0F:
            parts.append((e[1:11] + e[14:26] + e[28:32]).decode('utf-16-le', 'replace').split('\x00')[0])
            continue
        if e[11] & 0xC0 or e[:11] in (DOT, b'..' + b' ' * 9):
            parts = []
            continue
        base = e[1:8].rstrip(b' ').decode('cp866', 'replace')
        ext = e[8:11].rstrip(b' ').decode('cp866', 'replace')
        short = ('_' if e[0] == 0xE5 else e[:1].decode('cp866', 'replace')) + base + ('.' + ext if ext else '')
        name = ''.join(reversed(parts)) or short
        parts = []
        hi = struct.unpack_from('<H', e, 20)[0]
        lo = struct.unpack_from('<H', e, 26)[0]
        size = struct.unpack_from('<I', e, 28)[0]
        md = struct.unpack_from('<H', e, 24)[0]
        out.append(dict(name=name, isdir=bool(e[11] & 0x10), hi=hi, lo=lo, size=size, deleted=e[0] == 0xE5,
                        date=f'{1980 + (md >> 9)}-{(md >> 5) & 15:02d}-{md & 31:02d}'))
    return out


def candidates(e, near):
    if e['hi']:
        c = (e['hi'] << 16) | e['lo']
        return [c] if 2 <= c <= MAXCL else []
    his = sorted(range(0, (MAXCL >> 16) + 1), key=lambda h: abs(h - (near >> 16)))
    return [c for c in ((h << 16) | e['lo'] for h in his) if 2 <= c <= MAXCL]


def safe(name):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .')[:150] or 'noname'


report = []
seen_dirs = set()


def recover_dir(cl, path, depth=0):
    if cl in seen_dirs or depth > 12:
        return
    seen_dirs.add(cl)
    buf = rd(off(cl), CS)
    for e in entries(buf):
        if not e['deleted']:
            continue  # live entries are ordinary files of the volume, handled elsewhere
        if e['isdir']:
            sub = None
            for c in candidates(e, cl):
                o = off(c)
                if covered(o, o + 64) == 64:
                    h = rd(o, 64)
                    own = (int.from_bytes(h[20:22], 'little') << 16) | int.from_bytes(h[26:28], 'little')
                    par = (int.from_bytes(h[52:54], 'little') << 16) | int.from_bytes(h[58:60], 'little')
                    if h[:11] == DOT and own == c and c != cl and par == cl and FAT[c] == 0:
                        sub = c
                        break
            report.append((path, e['name'] + '/', e['date'], e['size'], 'folder found' if sub else 'folder lost', ''))
            if sub:
                recover_dir(sub, os.path.join(path, safe(e['name'])), depth + 1)
            continue
        ext = e['name'].rsplit('.', 1)[-1] if '.' in e['name'] else ''
        n = max(1, -(-e['size'] // CS))
        best, state = None, 'not found'
        for c in candidates(e, cl):
            o = off(c)
            if covered(o, o + 512) < 512 or FAT[c] != 0:
                continue
            ok = type_ok(ext, rd(o, 1024))
            if ok:
                best = c
                break
            if ok is None and e['hi']:
                best, state = c, 'unverified type'
                break
        saved = ''
        if best is not None and e['size'] > 0:
            o = off(best)
            free = int(np.count_nonzero(FAT[best:best + n] == 0))
            have = covered(o, o + e['size'])
            if state != 'unverified type':
                state = 'intact' if free == n and have == e['size'] else f'partial ({free}/{n} clusters free, {have * 100 // e["size"]}% read)'
            d = os.path.join(OUT, path)
            os.makedirs(d, exist_ok=True)
            saved = os.path.join(d, safe(e['name']))
            if os.path.exists(saved):
                saved += f'.{best}'
            with open(saved, 'wb') as f:
                pos, end = o, o + e['size']
                while pos < end:
                    k = min(8 << 20, end - pos)
                    f.write(rd(pos, k))
                    pos += k
        report.append((path, e['name'], e['date'], e['size'], state, saved))


def main():
    os.makedirs(OUT, exist_ok=True)
    folders = []
    for fp in FOUND:
        for line in open(fp, encoding='utf-8'):
            p = line.split('\t')
            if p[0] == 'fat-folder':
                folders.append(int(p[1]))
    recover_dir(2, 'root')  # deleted entries in the root directory itself
    for o in sorted(set(folders)):
        cl = (o - DS) // CS + 2
        h = rd(o, 64)
        dd = struct.unpack_from('<H', h, 24)[0]
        recover_dir(cl, f'folder_{cl}_{1980 + (dd >> 9)}-{(dd >> 5) & 15:02d}')
    with open(os.path.join(OUT, 'report.tsv'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('folder\tname\tdate\tsize\tstate\tsaved_as\n')
        for r in report:
            f.write('\t'.join(map(str, r)) + '\n')
    files = [r for r in report if not r[1].endswith('/')]
    intact = [r for r in files if r[4] == 'intact']
    print(f'old folders scanned: {len(seen_dirs)}; entries {len(report)}; files {len(files)}; '
          f'intact {len(intact)} ({sum(r[3] for r in intact) / 1e6:.1f} MB); '
          f'partial {sum(1 for r in files if r[4].startswith("partial"))}; '
          f'not found {sum(1 for r in files if r[4] == "not found")}')
    for r in report:
        if r[1].lower().endswith(('.avi', '.mkv', '.divx', '.mpg', '.srt', '.db', '.ini', '.log', '.idx')):
            continue
        if 'RestorePoint' in r[1] or 'HANGE.LOG' in r[1]:
            continue
        print(f'  {r[0]} | {r[1]} | {r[2]} | {r[3]} B | {r[4]}')


main()
