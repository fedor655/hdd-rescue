#!/usr/bin/env python3
"""Look for Bitcoin wallet traces in the rescued parts of the image (read-only).

Reports only WHERE something was found (byte offset, FAT cluster) and its type - never key
material. Private-key strings are recognised by their base58check checksum and counted; the
string itself is not printed or written anywhere.
Usage: python walletscan.py <image> <mapfile> <hits_tsv> [max_bytes]
"""
import hashlib
import re
import sys
import time

import numpy as np

IMG, MAP, OUTF = sys.argv[1:4]
MAXB = int(float(sys.argv[4])) if len(sys.argv) > 4 else None
DS, CS = 183147008, 32768
CHUNK = 32 << 20
OVER = 256
B58 = b'123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
B58V = {c: i for i, c in enumerate(B58)}
LITERALS = {
    b'\x0adefaultkey': 'wallet.dat record (defaultkey)',
    b'\x04mkey\x01\x00\x00\x00': 'wallet.dat encryption master key (mkey)',
    b'\x04ckey!': 'wallet.dat encrypted key record (ckey)',
    b'seed_version': 'Electrum wallet (seed_version)',
    b'master_public_key': 'Electrum wallet (master_public_key)',
    b'org.bitcoin.production': 'MultiBit/bitcoinj wallet',
    b'# KEEP YOUR PRIVATE KEYS SAFE': 'MultiBit key export',
    b'# Wallet dump created by Bitcoin': 'Bitcoin-Qt dumpwallet file',
    b'\xbaWALLET\x00': 'Armory wallet',
    b'"sharedKey"': 'blockchain.info wallet backup',
    b'Bitcoin Address': 'text mentioning "Bitcoin Address"',
}
WIF = re.compile(rb'(?<![1-9A-HJ-NP-Za-km-z])(5[HJK][1-9A-HJ-NP-Za-km-z]{49}|[KL][1-9A-HJ-NP-Za-km-z]{51})'
                 rb'(?![1-9A-HJ-NP-Za-km-z])')
BIP38 = re.compile(rb'(?<![1-9A-HJ-NP-Za-km-z])6P[RY][1-9A-HJ-NP-Za-km-z]{55}(?![1-9A-HJ-NP-Za-km-z])')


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


def text_runs(buf, n, blk=4096):
    """Byte ranges of buf[:n] made of mostly-printable 4 KiB blocks (keys only live in text)."""
    nb = n // blk
    if nb == 0:
        return [(0, len(buf))]
    a = np.frombuffer(buf, dtype=np.uint8, count=nb * blk).reshape(nb, blk)
    pr = ((a >= 0x20) & (a < 0x7F)) | (a == 9) | (a == 10) | (a == 13)
    idx = np.nonzero(pr.mean(axis=1) > 0.6)[0]
    runs = []
    for i in idx:
        s, e = max(int(i) * blk - 64, 0), min((int(i) + 1) * blk + 64, len(buf))
        if runs and s <= runs[-1][1]:
            runs[-1][1] = e
        else:
            runs.append([s, e])
    if nb * blk < n:
        runs.append([max(nb * blk - 64, 0), len(buf)])
    return runs


def wif_ok(s):
    n = 0
    for c in s:
        n = n * 58 + B58V[c]
    raw = n.to_bytes((n.bit_length() + 7) // 8, 'big')
    if raw[:1] != b'\x80' or len(raw) not in (37, 38):
        return False
    return hashlib.sha256(hashlib.sha256(raw[:-4]).digest()).digest()[:4] == raw[-4:]


def main():
    resc = [(p, s) for p, s, st in read_map(MAP) if st == '+']
    total = sum(s for _, s in resc) if MAXB is None else MAXB
    counts, first_off = {}, {}
    t0, done, nxt = time.time(), 0, 0
    with open(IMG, 'rb', buffering=0) as f, open(OUTF, 'w', encoding='utf-8', newline='\n') as out:
        out.write('type\toffset\tcluster\n')

        def hit(kind, off):
            counts[kind] = counts.get(kind, 0) + 1
            first_off.setdefault(kind, off)
            if counts[kind] <= 2000:
                out.write(f'{kind}\t{off}\t{(off - DS) // CS + 2 if off >= DS else -1}\n')

        for pos, size in resc:
            off, end = pos, pos + size
            while off < end and (MAXB is None or done < MAXB):
                n = min(CHUNK, end - off)
                f.seek(off)
                buf = f.read(n + OVER if off + n + OVER <= end else n)
                for lit, kind in LITERALS.items():
                    i = buf.find(lit)
                    while i != -1 and i < n:
                        hit(kind, off + i)
                        i = buf.find(lit, i + 1)
                first_cl = off if off >= DS and (off - DS) % CS == 0 else DS + (max(off - DS, 0) // CS + 1) * CS
                for c in range(first_cl - off, n, CS):
                    if buf[c + 12:c + 16] == b'\x62\x31\x05\x00':
                        hit('Berkeley DB file start (wallet.dat format)', off + c)
                for a, z in text_runs(buf, n):
                    for m in WIF.finditer(buf, a, z):
                        if m.start() < n and wif_ok(m.group(1)):
                            hit('PRIVATE KEY (WIF, checksum valid)', off + m.start())
                    for m in BIP38.finditer(buf, a, z):
                        if m.start() < n:
                            hit('BIP38 encrypted private key', off + m.start())
                off += n
                done += n
                if done >= nxt:
                    el = max(time.time() - t0, 1e-6)
                    print(f'{time.strftime("%H:%M:%S")} {done / 1e9:6.1f}/{total / 1e9:.1f} GB '
                          f'{done / 1e6 / el:4.0f} MB/s hits {sum(counts.values())}', flush=True)
                    nxt += 10_000_000_000
    print(f'done: {done / 1e9:.1f} GB in {time.time() - t0:.0f} s')
    for kind, c in sorted(counts.items(), key=lambda kv: -kv[1]):
        o = first_off[kind]
        print(f'  {kind}: {c} (first at byte {o}, cluster {(o - DS) // CS + 2 if o >= DS else "-"})')
    if not counts:
        print('  nothing found')


main()
