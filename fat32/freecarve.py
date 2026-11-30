#!/usr/bin/env python3
"""Look for remains of deleted files in the free clusters of the FAT32 volume (read-only on the image).

Only clusters that are free in the FAT now and rescued in the image are examined. At every free
cluster start the first bytes are matched against file signatures (a deleted file always starts at a
cluster start). Photos are carved up to their real JPEG end (or the end of the free run if the rest
was overwritten); documents and archives up to their end marker or the end of the free run; videos
are reported, and carved only when they look like camera/phone videos. Old FAT folder clusters
found in free space are listed with their file names.
Usage: python freecarve.py <image> <mapfile> <free_ranges.tsv> <out_dir>
"""
import bisect
import collections
import os
import struct
import sys

IMG, MAP, FREE, OUT = sys.argv[1:5]
DS, CS = 183147008, 32768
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


def rescued_parts(a, b):
    out = []
    i = max(bisect.bisect_right(STARTS, a) - 1, 0)
    while i < len(RESC) and RESC[i][0] < b:
        lo, hi = max(a, RESC[i][0]), min(b, RESC[i][1])
        if hi > lo:
            out.append((lo, hi))
        i += 1
    return out


img = open(IMG, 'rb')


def rd(pos, n):
    img.seek(pos)
    return img.read(n)


def parse_tiff(t):
    e = '<' if t[:2] == b'II' else '>' if t[:2] == b'MM' else None
    if not e:
        return {}
    out = {}

    def u16(o):
        return struct.unpack_from(e + 'H', t, o)[0]

    def u32(o):
        return struct.unpack_from(e + 'I', t, o)[0]

    def ifd(o, want):
        for k in range(min(u16(o), 200)):
            p = o + 2 + 12 * k
            tag, typ, cnt = u16(p), u16(p + 2), u32(p + 4)
            if tag in want:
                if typ == 2:
                    vo = p + 8 if cnt <= 4 else u32(p + 8)
                    out[want[tag]] = t[vo:vo + cnt].split(b'\0')[0].decode('latin-1', 'replace').strip()
                elif typ == 4:
                    out[want[tag]] = u32(p + 8)
    try:
        ifd(u32(4), {0x10F: 'make', 0x110: 'model', 0x132: 'datetime', 0x8769: 'exif'})
        if 'exif' in out:
            ifd(out['exif'], {0x9003: 'taken'})
    except Exception:
        pass
    return out


def jpeg_info_end(start, limit):
    """Return (exif dict, end offset or None, header_ok)."""
    head = rd(start, min(1 << 17, limit - start))
    info, i = {}, 2
    while i + 4 <= len(head):
        if head[i] != 0xFF:
            return info, None, False
        m = head[i + 1]
        if m == 0xFF:
            i += 1
            continue
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        ln = (head[i + 2] << 8) | head[i + 3]
        if m == 0xE1 and head[i + 4:i + 10] == b'Exif\0\0':
            info = parse_tiff(head[i + 10:i + 2 + ln])
        i += 2 + ln
        if m == 0xDA:
            break
    else:
        return info, None, i >= len(head)
    pos = start + i
    while pos < limit:
        chunk = rd(pos, min(1 << 20, limit - pos))
        if not chunk:
            break
        j = chunk.find(b'\xff\xd9')
        if j >= 0:
            return info, pos + j + 2, True
        pos += max(len(chunk) - 1, 1)
    return info, None, True


def find_marker(start, limit, marker, cap):
    pos, end = start, min(limit, start + cap)
    while pos < end:
        chunk = rd(pos, min(1 << 20, end - pos) + len(marker))
        j = chunk.find(marker)
        if j >= 0 and pos + j < end:
            return pos + j
        pos += 1 << 20
    return None


def mp4_end(start, limit):
    pos, known = start, {b'ftyp', b'moov', b'mdat', b'free', b'skip', b'wide', b'uuid', b'pnot',
                         b'meta', b'moof', b'mfra', b'styp', b'sidx', b'PICT'}
    while pos + 8 <= limit:
        h = rd(pos, 16)
        size, typ = struct.unpack('>I', h[:4])[0], h[4:8]
        if typ not in known:
            break
        if size == 1:
            size = struct.unpack('>Q', h[8:16])[0]
        elif size == 0:
            return limit
        if size < 8:
            break
        pos += size
    return min(pos, limit)


def sig(b):
    if b[:3] == b'\xff\xd8\xff':
        return 'jpg'
    if b[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if b[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    if b[:4] in (b'II*\x00', b'MM\x00*'):
        return 'tif-raw'
    if b[:4] == b'RIFF' and b[8:12] == b'AVI ':
        return 'avi'
    if b[:4] == b'RIFF' and b[8:12] == b'WAVE':
        return 'wav'
    if b[4:8] == b'ftyp':
        return 'mp4-mov'
    if b[4:8] in (b'moov', b'mdat', b'wide'):
        return 'mov-old'
    if b[:4] == b'\x00\x00\x01\xba':
        return 'mpg'
    if b[4] == 0x47 and b[196] == 0x47 and b[388] == 0x47:
        return 'mts'
    if b[0] == 0x47 and b[188] == 0x47 and b[376] == 0x47:
        return 'ts'
    if b[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
        return 'doc-xls(ole)'
    if b[:5] == b'%PDF-':
        return 'pdf'
    if b[:4] == b'PK\x03\x04':
        return 'zip-docx'
    if b[:6] == b'Rar!\x1a\x07':
        return 'rar'
    if b[:6] == b'7z\xbc\xaf\x27\x1c':
        return '7z'
    if b[:3] == b'ID3':
        return 'mp3'
    if b[:2] == b'MZ':
        return 'exe-dll'
    if b[12:16] == b'\x62\x31\x05\x00':
        return 'berkeleydb(wallet.dat format)'
    if b[:11] == DOT and b[11] & 0x10 and b[32:34] == b'..':
        return 'fat-folder'
    if b[:4] == b'{\\rt':
        return 'rtf'
    pr = sum(1 for c in b[:512] if 32 <= c < 127 or c in (9, 10, 13))
    if pr > 500:
        return 'text'
    return None


def dir_listing(b):
    names, parts = [], []
    for eo in range(0, len(b) - 31, 32):
        e = b[eo:eo + 32]
        if e[0] == 0:
            break
        if e[11] == 0x0F:
            parts.append((e[1:11] + e[14:26] + e[28:32]).decode('utf-16-le', 'replace').split('\x00')[0])
            continue
        if e[11] & 0xC0:
            parts = []
            continue
        short = (e[:8].rstrip(b' ') + (b'.' + e[8:11].rstrip(b' ') if e[8:11].strip() else b'')).decode('cp866', 'replace')
        name = ''.join(reversed(parts)) or short
        parts = []
        size = struct.unpack_from('<I', e, 28)[0]
        md = struct.unpack_from('<H', e, 24)[0]
        names.append(f'{"[DEL] " if e[0] == 0xE5 else ""}{"<DIR> " if e[11] & 0x10 else ""}{name} '
                     f'({size} B, {1980 + (md >> 9)}-{(md >> 5) & 15:02d}-{md & 31:02d})')
    return names


def main():
    os.makedirs(OUT, exist_ok=True)
    runs = []
    with open(FREE, encoding='utf-8') as f:
        for line in f:
            p = line.split('\t')
            if p[0].isdigit():
                runs.append((int(p[0]), int(p[0]) + int(p[1])))
    counts, sizes, examples = collections.Counter(), collections.Counter(), collections.defaultdict(list)
    cams, folders, carved = collections.Counter(), [], 0
    total = 0
    idx = open(os.path.join(OUT, 'found.tsv'), 'w', encoding='utf-8', newline='\n')
    idx.write('type\toffset\tcluster\tbytes\tinfo\tsaved_as\n')
    for a, b in runs:
        for lo, hi in rescued_parts(a, b):
            total += hi - lo
            c0 = lo if (lo - DS) % CS == 0 else DS + ((lo - DS) // CS + 1) * CS
            for p in range(c0, hi - 512, CS):
                h = rd(p, 1024)
                t = sig(h)
                if not t:
                    continue
                cl = (p - DS) // CS + 2
                info, end, save = '', None, False
                if t == 'jpg':
                    ex, end, ok = jpeg_info_end(p, hi)
                    if not ok:
                        continue
                    info = ' '.join(str(ex.get(k, '')) for k in ('make', 'model')).strip()
                    taken = ex.get('taken') or ex.get('datetime') or ''
                    if info:
                        cams[info] += 1
                    info = f'{info} {taken}'.strip() + ('' if end else ' (end overwritten)')
                    save = True
                elif t in ('png', 'gif', 'rtf', 'text'):
                    end = min(hi, p + (4 << 20))
                    save = t != 'text' or True
                elif t == 'doc-xls(ole)':
                    nfat = struct.unpack_from('<I', h, 0x2C)[0]
                    end = min(hi, p + min(nfat * 128 * 512 + 512, 64 << 20))
                    save = True
                elif t == 'pdf':
                    e2 = find_marker(p, hi, b'%%EOF', 200 << 20)
                    end = (e2 + 6) if e2 else hi
                    save = True
                elif t == 'zip-docx':
                    e2 = find_marker(p, hi, b'PK\x05\x06', 400 << 20)
                    end = (e2 + 22 + struct.unpack('<H', rd(e2 + 20, 2))[0]) if e2 else hi
                    save = True
                elif t in ('rar', '7z'):
                    end, save = min(hi, p + (400 << 20)), True
                elif t == 'avi':
                    end = min(hi, p + 8 + struct.unpack_from('<I', h, 4)[0])
                    vi = h.find(b'vids')
                    codec = h[vi + 4:vi + 8].decode('latin-1', 'replace') if vi >= 0 else '?'
                    info = f'codec {codec}' + (' date-chunk' if b'IDIT' in h else '')
                    save = codec.lower() in ('mjpg', 'avi1', 'jpeg', 'dvsd', 'dv25', 'h264') or b'IDIT' in h
                elif t in ('mp4-mov', 'mov-old'):
                    end = mp4_end(p, hi)
                    info = f'brand {h[8:12].decode("latin-1", "replace")}' if t == 'mp4-mov' else 'quicktime'
                    save = h[8:12] in (b'qt  ', b'3gp4', b'3gp5', b'3gp6', b'3g2a', b'MSNV', b'avc1', b'CAEP')
                elif t == 'fat-folder':
                    names = dir_listing(rd(p, CS))
                    folders.append((p, cl, names))
                    info = f'{len(names)} entries'
                elif t == 'berkeleydb(wallet.dat format)':
                    end, save = min(hi, p + (16 << 20)), True
                counts[t] += 1
                if end:
                    sizes[t] += end - p
                if len(examples[t]) < 6:
                    examples[t].append(f'{info} @ {p}'.strip())
                path = ''
                if save and end and end > p:
                    ext = {'doc-xls(ole)': 'doc', 'zip-docx': 'zip', 'mp4-mov': 'mp4', 'mov-old': 'mov',
                           'berkeleydb(wallet.dat format)': 'bdb', 'text': 'txt'}.get(t, t)
                    d = os.path.join(OUT, ext)
                    os.makedirs(d, exist_ok=True)
                    path = os.path.join(d, f'{p}.{ext}')
                    with open(path, 'wb') as o:
                        pos = p
                        while pos < end:
                            n = min(8 << 20, end - pos)
                            o.write(rd(pos, n))
                            pos += n
                    carved += 1
                idx.write(f'{t}\t{p}\t{cl}\t{(end - p) if end else ""}\t{info}\t{path}\n')
    idx.close()
    print(f'free space examined (rescued part): {total / 1e9:.2f} GB')
    for t, n in counts.most_common():
        print(f'  {t}: {n} starts, ~{sizes[t] / 1e6:.1f} MB | e.g. {"; ".join(examples[t][:3])}')
    print(f'carved to {OUT}: {carved} files')
    if cams:
        print('photos by camera:', ', '.join(f'{k}: {v}' for k, v in cams.most_common(10)))
    for p, cl, names in folders[:25]:
        print(f'old folder cluster {cl}: ' + ' | '.join(names[:12]) + (' ...' if len(names) > 12 else ''))


main()
