"""Offline test of readdisk.py: a simulated failing disk, a synthetic mapfile, no real device or data.

Checks that bad areas are never marked as rescued, that the mapfile survives a save/load round trip,
that a step with an exhausted error budget is cut short while the job goes on, and that the real
unbuffered ReadFile path returns the same bytes as a normal read.
Run: python -I test_readdisk.py
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import readdisk as rd  # noqa: E402

TMP = tempfile.mkdtemp(prefix='readdisk_test_')
rd.LOG = os.path.join(TMP, 'test.log')
rd.STATUS = os.path.join(TMP, 'status.txt')
rd.JOBS = os.path.join(TMP, 'jobs')
MAP = os.path.join(TMP, 'test.map')
GiB = 1 << 30
BAD = [(50_000, 60_000), (91_700_000, 91_712_000), (300_000_000, 300_004_096), (500_000_000, 600_000_000)]


def fresh_map():
    """First 32 KiB already rescued, everything else non-tried."""
    with open(MAP, 'w', encoding='ascii') as f:
        f.write('# synthetic test map\n0x0     ?     1\n')
        f.write(f'0x0 {0x8000:#x} +\n{0x8000:#x} {rd.DISK_SIZE - 0x8000:#x} ?\n')
    return rd.MapFile(MAP)


class FakeDisk:
    def __init__(self):
        self.reads = self.fails = 0

    def read(self, pos, n):
        self.reads += 1
        if any(pos < z and pos + n > a for a, z in BAD):
            self.fails += 1
            return None, 23, 0.01  # ERROR_CRC, like a medium error
        return b'\x5a' * n, 0, 0.0


class FakeImage:
    def __init__(self):
        self.bytes = 0

    def write(self, pos, data):
        self.bytes += len(data)

    def sync(self):
        pass


def no_bad_marked(mp):
    for a, z in BAD:
        for p, n, st in mp.b:
            if st == '+' and p < z and p + n > a:
                raise SystemExit(f'FAIL: bad area {a}-{z} marked rescued at {p}+{n}')


mp = fresh_map()
disk, img = FakeDisk(), FakeImage()
run = rd.Runner(disk, img, mp)
job = rd.validate({'steps': [
    {'phase': 'fast', 'ranges': [[91597824, 183147008, 'FAT2'], [183147008, GiB, 'data']]},
    {'phase': 'fast', 'ranges': [[48640, 91597824, 'FAT1']], 'reverse': True},
    {'phase': 'trim', 'ranges': [[0, GiB, 'first GiB']]},
], 'max_errors': 1000})
print('job outcome:', run.run_job('test', job), '| reads', disk.reads, 'fails', disk.fails)
print('first GiB now:', {k: v for k, v in mp.summary(0, GiB).items() if v})
no_bad_marked(mp)
assert rd.MapFile(MAP).b == mp.b, 'FAIL: saved mapfile differs after reload'
print('OK: bad areas never marked rescued; mapfile round trip identical')

mp = fresh_map()
run = rd.Runner(FakeDisk(), FakeImage(), mp)
job = rd.validate({'steps': [
    {'phase': 'fast', 'ranges': [[48640, GiB, 'all']]},
    {'phase': 'trim', 'ranges': [[0, GiB, 'first GiB']], 'max_errors': 3},
    {'phase': 'fast', 'ranges': [[48640, GiB, 'again']], 'reverse': True},
]})
print('budget test outcome:', run.run_job('budget', job))
log = open(rd.LOG, encoding='utf-8').read()
assert 'cut short: step error limit 3' in log and 'STEP 3 done' in log, 'FAIL: step budget handling'
no_bad_marked(mp)
print('OK: exhausted step is cut short and the next step still runs')

path = os.path.join(TMP, 'readfile.bin')
with open(path, 'wb') as f:
    f.write(os.urandom(4 << 20))
data, err, dt = rd.Disk(path).read(1 << 20, 1 << 20)
with open(path, 'rb') as f:
    f.seek(1 << 20)
    assert data == f.read(1 << 20), f'FAIL: unbuffered ReadFile mismatch (error {err})'
print('OK: unbuffered ReadFile path returns the same bytes')
print('all tests passed; temp folder', TMP)
