#!/usr/bin/env python3
r"""Read-only, targeted reader for the failing Toshiba disk on Windows (run elevated).

Serves jobs from E:\toshiba_rescue\jobs\*.json. A job is a list of steps (phase + byte ranges).
Phases follow GNU ddrescue's model and mapfile format, so ddrescue can continue later:
  fast   - read non-tried areas ('?') in large blocks; a failed block becomes non-trimmed ('*')
  trim   - for each '*' block read 4 KiB units inward from both edges until an error; the
           failing units become bad ('-'), the middle becomes non-scraped ('/')
  scrape - read each 4 KiB unit of '/' areas
  retry  - read each 4 KiB unit of '-' areas once more
The disk is opened with read access only and identified by exact size and model. Data goes
into the image at the same offsets. jobs\STOP aborts the current job; jobs\QUIT ends the server.
Image and mapfile paths are fixed here; a job file can only choose ranges, phases and limits.
"""
import ctypes
import json
import os
import shutil
import sys
import time
from ctypes import wintypes

DISK_SIZE = 750156374016
MODEL = 'MQ01ABD075'
BASE = r'E:\toshiba_rescue'
IMG = os.path.join(BASE, 'toshiba.img')
MAP = os.path.join(BASE, 'toshiba.map')
JOBS = os.path.join(BASE, 'jobs')
LOG = os.path.join(BASE, 'readdisk.log')
STATUS = os.path.join(BASE, 'readdisk_status.txt')
UNIT = 4096
MAXBLOCK = 4 << 20
GONE = {2, 3, 6, 21, 55, 433, 1167}  # not found / invalid handle / not ready / device removed
PHASE_CHAR = {'fast': '?', 'trim': '*', 'scrape': '/', 'retry': '-'}

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                         ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong),
                                 wintypes.DWORD]
k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.VirtualAlloc.restype = wintypes.LPVOID
k32.VirtualAlloc.argtypes = [wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
k32.SetThreadExecutionState.restype = wintypes.DWORD
k32.SetThreadExecutionState.argtypes = [wintypes.DWORD]
k32.GetStdHandle.restype = wintypes.HANDLE
k32.GetStdHandle.argtypes = [wintypes.DWORD]
INVALID = ctypes.c_void_p(-1).value


class Stop(Exception):
    """Abort the whole job."""


class StepLimit(Exception):
    """The current step used up its budget; the job continues with the next step."""


class Gone(Exception):
    """The device disappeared."""


def log(msg):
    line = f'{time.strftime("%Y-%m-%d %H:%M:%S")} {msg}'
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    print(line, flush=True)


def open_dev(path, flags=0):
    h = k32.CreateFileW(path, 0x80000000, 3, None, 3, flags, None)  # GENERIC_READ only
    if h in (None, INVALID):
        return None, ctypes.get_last_error()
    return h, 0


def dev_length(h):
    out, n = ctypes.c_longlong(0), wintypes.DWORD(0)
    ok = k32.DeviceIoControl(h, 0x7405C, None, 0, ctypes.byref(out), 8, ctypes.byref(n), None)
    return out.value if ok else None


def dev_product(h):
    q, out, n = (ctypes.c_ubyte * 12)(), (ctypes.c_ubyte * 1024)(), wintypes.DWORD(0)
    if not k32.DeviceIoControl(h, 0x2D1400, q, 12, out, 1024, ctypes.byref(n), None):
        return ''
    raw = bytes(out)

    def field(off):
        o = int.from_bytes(raw[off:off + 4], 'little')
        if not 0 < o < len(raw):
            return ''
        z = raw.find(b'\0', o)
        return raw[o:z if z > 0 else len(raw)].decode('ascii', 'replace').strip()
    return f'{field(12)} {field(16)}'.strip()


def find_disk():
    found = []
    for i in range(32):
        path = rf'\\.\PhysicalDrive{i}'
        h, _ = open_dev(path)
        if h is None:
            continue
        try:
            ln, pr = dev_length(h), dev_product(h)
        finally:
            k32.CloseHandle(h)
        if ln == DISK_SIZE and MODEL in pr:
            found.append((path, pr))
    return found


class Disk:
    def __init__(self, path):
        h, err = open_dev(path, 0x20000000)  # FILE_FLAG_NO_BUFFERING
        if h is None:
            raise OSError(f'cannot open {path}: error {err}')
        self.h = h
        self.buf = k32.VirtualAlloc(None, MAXBLOCK, 0x3000, 0x04)  # page-aligned buffer

    def read(self, pos, n):
        t = time.time()
        if not k32.SetFilePointerEx(self.h, pos, None, 0):
            return None, ctypes.get_last_error(), time.time() - t
        got = wintypes.DWORD(0)
        ok = k32.ReadFile(self.h, self.buf, n, ctypes.byref(got), None)
        dt = time.time() - t
        if not ok:
            return None, ctypes.get_last_error(), dt
        if got.value != n:
            return None, -1, dt
        return ctypes.string_at(self.buf, n), 0, dt


class Image:
    def __init__(self, path):
        self.fd = os.open(path, os.O_RDWR | os.O_BINARY)

    def write(self, pos, data):
        os.lseek(self.fd, pos, 0)
        mv = memoryview(data)
        while mv:
            mv = mv[os.write(self.fd, mv):]

    def sync(self):
        os.fsync(self.fd)


class MapFile:
    def __init__(self, path):
        self.path, rows, first = path, [], True
        with open(path, encoding='ascii') as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith('#'):
                    continue
                p = s.split()
                if first:
                    first = False
                    continue
                rows.append([int(p[0], 0), int(p[1], 0), p[2]])
        pos = 0
        for r in rows:
            if r[0] != pos or r[2] not in '?*/-+':
                raise ValueError(f'mapfile is not contiguous at {r[0]:#x}')
            pos += r[1]
        if pos != DISK_SIZE:
            raise ValueError(f'mapfile covers {pos} bytes, expected {DISK_SIZE}')
        self.b, self.dirty, self.last_save = rows, False, time.time()

    def _idx(self, pos):
        lo, hi = 0, len(self.b) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.b[mid][0] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def _split(self, pos):
        if pos >= DISK_SIZE:
            return len(self.b)
        i = self._idx(pos)
        p, s, st = self.b[i]
        if p == pos:
            return i
        self.b[i] = [p, pos - p, st]
        self.b.insert(i + 1, [pos, p + s - pos, st])
        return i + 1

    def set(self, pos, size, st):
        i = self._split(pos)
        j = self._split(pos + size)
        self.b[i:j] = [[pos, size, st]]
        if i + 1 < len(self.b) and self.b[i + 1][2] == st:
            self.b[i][1] += self.b[i + 1][1]
            del self.b[i + 1]
        if i > 0 and self.b[i - 1][2] == st:
            self.b[i - 1][1] += self.b[i][1]
            del self.b[i]
        self.dirty = True

    def segments(self, start, end, sts):
        out, i = [], self._idx(start)
        while i < len(self.b) and self.b[i][0] < end:
            p, s, st = self.b[i]
            a, z = max(p, start), min(p + s, end)
            if z > a and st in sts:
                out.append((a, z - a))
            i += 1
        return out

    def summary(self, start=0, end=DISK_SIZE):
        c = {k: 0 for k in '+?*/-'}
        for st in c:
            c[st] = sum(n for _, n in self.segments(start, end, st))
        return c

    def save(self, cur_pos=0, cur_status='+'):
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='ascii', newline='\n') as f:
            f.write('# Mapfile. Written by readdisk.py in GNU ddrescue mapfile format\n')
            f.write(f'# Current time: {time.strftime("%Y-%m-%d %H:%M:%S")}\n')
            f.write('# current_pos  current_status  current_pass\n')
            f.write(f'{cur_pos:#x}     {cur_status}               1\n')
            f.write('#      pos        size  status\n')
            for p, s, st in self.b:
                f.write(f'{p:#010x}  {s:#010x}  {st}\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self.dirty, self.last_save = False, time.time()


def fmt(n):
    return f'{n / 1e9:.2f} GB' if n >= 1e9 else f'{n / 1e6:.1f} MB'


class Runner:
    def __init__(self, disk, img, mp):
        self.disk, self.img, self.mp = disk, img, mp
        self.job, self.step, self.pos, self.char = '-', '-', 0, '+'
        self.last_status, self.last_err = 0, '-'
        self.jlim = {'job_max_errors': 10 ** 9, 'job_max_error_seconds': 10 ** 9}
        self.reset()
        self.begin_step({'max_errors': 3, 'max_error_seconds': 120, 'max_slow_reads': 3,
                         'slow_read_seconds': 25, 'max_seconds': 0})

    def reset(self):
        self.ok_bytes = self.errors = self.slow = 0
        self.err_time = 0.0
        self.t0 = time.time()

    def begin_step(self, lim):
        self.lim = lim
        self.e0, self.et0, self.s0, self.ts = self.errors, self.err_time, self.slow, time.time()

    def status(self, state='working'):
        el = max(time.time() - self.t0, 1e-6)
        line = (f'{time.strftime("%Y-%m-%d %H:%M:%S")} | {state} | job {self.job} | step {self.step} | '
                f'pos {self.pos} ({self.pos / 1e6:.1f} MB) | read ok {fmt(self.ok_bytes)} '
                f'({self.ok_bytes / el / 1e6:.1f} MB/s) | errors {self.errors} ({self.err_time:.0f} s) | '
                f'slow {self.slow} | last error: {self.last_err}\n')
        tmp = STATUS + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(line)
        os.replace(tmp, STATUS)
        self.last_status = time.time()

    def save(self):
        self.img.sync()
        self.mp.save(self.pos, self.char)

    def check(self):
        if os.path.exists(os.path.join(JOBS, 'STOP')) or os.path.exists(os.path.join(JOBS, 'QUIT')):
            raise Stop('stop requested')
        if self.slow - self.s0 >= self.lim['max_slow_reads']:
            raise Stop(f'{self.slow - self.s0} very slow reads in this step - disk struggling')
        if self.errors >= self.jlim['job_max_errors']:
            raise Stop(f'job error limit {self.jlim["job_max_errors"]} reached')
        if self.err_time >= self.jlim['job_max_error_seconds']:
            raise Stop(f'job time on errors exceeded {self.jlim["job_max_error_seconds"]} s')
        if self.errors - self.e0 >= self.lim['max_errors']:
            raise StepLimit(f'step error limit {self.lim["max_errors"]} reached')
        if self.err_time - self.et0 >= self.lim['max_error_seconds']:
            raise StepLimit(f'step time on errors exceeded {self.lim["max_error_seconds"]} s')
        now = time.time()
        if self.lim['max_seconds'] and now - self.ts >= self.lim['max_seconds']:
            raise StepLimit(f'step time budget {self.lim["max_seconds"]} s used')
        if self.mp.dirty and now - self.mp.last_save > 30:
            self.save()
        if now - self.last_status > 5:
            self.status()

    def read(self, pos, n):
        self.check()
        self.pos = pos
        data, err, dt = self.disk.read(pos, n)
        if dt > self.lim['slow_read_seconds']:
            self.slow += 1
            log(f'  slow read at {pos} (+{n}): {dt:.1f} s, result {"ok" if data else err}')
        if data is not None:
            self.img.write(pos, data)
            self.ok_bytes += n
            return True
        if err in GONE:
            raise Gone(f'device error {err} at {pos}')
        self.errors += 1
        self.err_time += dt
        self.last_err = f'{err} at {pos} after {dt:.1f} s'
        log(f'  read error {err} at {pos} (+{n}) after {dt:.1f} s')
        return False

    def fast(self, a, z, block, reverse, max_skip):
        segs = self.mp.segments(a, z, '?')
        bad_run, skip = 0, 0
        for sp, sn in (reversed(segs) if reverse else segs):
            lo, hi = sp, sp + sn
            while hi > lo:
                if reverse:
                    n = min((hi % block) or block, hi - lo)
                    p = hi - n
                else:
                    n = min(block - (lo % block), hi - lo)
                    p = lo
                if self.read(p, n):
                    self.mp.set(p, n, '+')
                    bad_run, skip = 0, 0
                    jump = 0
                else:
                    self.mp.set(p, n, '*')
                    bad_run += 1
                    jump = 0
                    if bad_run >= 2:
                        skip = min(max(skip * 2, 16 << 20), max_skip)
                        jump = skip
                        log(f'  {bad_run} failed blocks in a row: skipping {skip >> 20} MiB (left non-tried)')
                if reverse:
                    hi = max(p - jump, lo)
                else:
                    lo = min(p + n + jump, hi)

    def edge_trim(self, a, z):
        for sp, sn in self.mp.segments(a, z, '*'):
            lo, hi = sp, sp + sn
            while lo < hi:
                n = min(UNIT - (lo % UNIT), hi - lo)
                ok = self.read(lo, n)
                self.mp.set(lo, n, '+' if ok else '-')
                lo += n
                if not ok:
                    break
            while hi > lo:
                n = min((hi % UNIT) or UNIT, hi - lo)
                ok = self.read(hi - n, n)
                self.mp.set(hi - n, n, '+' if ok else '-')
                hi -= n
                if not ok:
                    break
            if hi > lo:
                self.mp.set(lo, hi - lo, '/')

    def unit_pass(self, a, z, src):
        for sp, sn in self.mp.segments(a, z, src):
            lo, hi = sp, sp + sn
            while lo < hi:
                n = min(UNIT - (lo % UNIT), hi - lo)
                ok = self.read(lo, n)
                self.mp.set(lo, n, '+' if ok else '-')
                lo += n

    def run_job(self, name, job):
        self.job = name
        defaults = {'max_errors': 100, 'max_error_seconds': 1200, 'max_slow_reads': 6,
                    'slow_read_seconds': 25, 'max_seconds': 0, 'block': 1 << 20, 'max_skip': 256 << 20}
        steps = job['steps']
        outcome = 'finished'
        self.reset()
        self.jlim = {'job_max_errors': int(job.get('job_max_errors', 150)),
                     'job_max_error_seconds': int(job.get('job_max_error_seconds', 2400))}
        try:
            for k, st in enumerate(steps, 1):
                self.begin_step({key: int(st.get(key, job.get(key, v))) for key, v in defaults.items()})
                phase = st['phase']
                self.char = PHASE_CHAR[phase]
                before = self.mp.summary()
                e0, b0 = self.errors, self.ok_bytes
                note = ''
                rr = st['ranges']
                log(f'STEP {k}/{len(steps)} {phase}: {len(rr)} range(s), {fmt(sum(z - a for a, z, _ in rr))}'
                    + (' reverse' if st.get('reverse') else ''))
                try:
                    for a, z, label in rr:
                        self.step = f'{k}/{len(steps)} {phase} {label}'
                        if z - a >= 16 << 20 or len(rr) <= 20:
                            log(f'  range {label}: {a}-{z} ({fmt(z - a)})')
                        if phase == 'fast':
                            self.fast(a, z, self.lim['block'], bool(st.get('reverse')), self.lim['max_skip'])
                        elif phase == 'trim':
                            self.edge_trim(a, z)
                        elif phase == 'scrape':
                            self.unit_pass(a, z, '/')
                        elif phase == 'retry':
                            self.unit_pass(a, z, '-')
                except StepLimit as e:
                    note = f' (cut short: {e})'
                after = self.mp.summary()
                log(f'STEP {k} done{note}: read ok {fmt(self.ok_bytes - b0)}, errors {self.errors - e0}; '
                    f'rescued total {fmt(after["+"])} (+{fmt(after["+"] - before["+"])})')
        except Stop as e:
            outcome = f'stopped: {e}'
        except Gone as e:
            outcome = f'DEVICE GONE: {e}'
        finally:
            self.save()
        el = time.time() - self.t0
        log(f'JOB {name} {outcome}; read ok {fmt(self.ok_bytes)} in {el:.0f} s, errors {self.errors} '
            f'({self.err_time:.0f} s), slow reads {self.slow}')
        return outcome


def validate(job):
    steps = job.get('steps')
    if not isinstance(steps, list) or not steps:
        raise ValueError('job needs a non-empty "steps" list')
    for st in steps:
        if st.get('phase') not in PHASE_CHAR:
            raise ValueError(f'bad phase {st.get("phase")!r}')
        rr = []
        for r in st.get('ranges', []):
            a, z = int(r[0]), int(r[1])
            label = str(r[2]) if len(r) > 2 else f'{a}-{z}'
            if not (0 <= a < z <= DISK_SIZE and a % 512 == 0 and z % 512 == 0):
                raise ValueError(f'bad range {r}')
            rr.append((a, z, label[:40]))
        if not rr:
            raise ValueError('step without ranges')
        st['ranges'] = rr
        b = int(st.get('block', job.get('block', 1 << 20)))
        if not (UNIT <= b <= MAXBLOCK and b % UNIT == 0):
            raise ValueError(f'bad block size {b}')
    return job


def configure():
    """Command-line overrides for the folder and the source-disk identity (defaults: constants above)."""
    import argparse
    global BASE, IMG, MAP, JOBS, LOG, STATUS, DISK_SIZE, MODEL
    ap = argparse.ArgumentParser(description='Read-only targeted disk reader (job server). Run elevated.')
    ap.add_argument('--base', default=BASE, help='folder with the image, mapfile and jobs')
    ap.add_argument('--image', default=os.path.basename(IMG), help='image file name inside --base')
    ap.add_argument('--map', default=os.path.basename(MAP), help='ddrescue mapfile name inside --base')
    ap.add_argument('--disk-size', type=int, default=DISK_SIZE, help='exact size of the source disk, bytes')
    ap.add_argument('--model', default=MODEL, help='text that must appear in the source disk model')
    a = ap.parse_args()
    BASE, DISK_SIZE, MODEL = a.base, a.disk_size, a.model
    IMG, MAP = os.path.join(BASE, a.image), os.path.join(BASE, a.map)
    JOBS, LOG = os.path.join(BASE, 'jobs'), os.path.join(BASE, 'readdisk.log')
    STATUS = os.path.join(BASE, 'readdisk_status.txt')


def main():
    configure()
    try:
        h = k32.GetStdHandle(0xFFFFFFF6)
        mode = wintypes.DWORD()
        if k32.GetConsoleMode(h, ctypes.byref(mode)):
            k32.SetConsoleMode(h, (mode.value | 0x80) & ~0x40)  # no QuickEdit: a click must not pause us
        k32.SetConsoleTitleW('Toshiba - чтение диска (не закрывать)')
    except Exception:
        pass
    print('Это окно читает диск Toshiba (только чтение). Не закрывайте его, пока Claude не скажет.\n', flush=True)
    os.makedirs(JOBS, exist_ok=True)
    disks = find_disk()
    if len(disks) != 1:
        log(f'SERVER: expected exactly one {MODEL} of {DISK_SIZE} bytes, found {disks}; exiting')
        time.sleep(30)
        return
    path, prod = disks[0]
    mp = MapFile(MAP)
    shutil.copy2(MAP, MAP + time.strftime('.before-readdisk-%Y%m%d-%H%M%S'))
    disk, img = Disk(path), Image(IMG)
    run = Runner(disk, img, mp)
    log(f'SERVER: {path} = {prod}, {DISK_SIZE} bytes; rescued so far {fmt(mp.summary()["+"])}')
    try:
        t = time.time()
        if run.read(0, UNIT):
            mp.set(0, UNIT, '+')
            mbr = ctypes.string_at(disk.buf, 512)
            pt = mbr[446:462]
            log(f'SERVER: sector 0 read in {time.time() - t:.1f} s; signature {mbr[510:512].hex()}, '
                f'partition type {pt[4]:#04x}, start LBA {int.from_bytes(pt[8:12], "little")}, '
                f'sectors {int.from_bytes(pt[12:16], "little")}')
        run.save()
    except (Stop, StepLimit, Gone) as e:
        log(f'SERVER: first read failed: {e}')
    while True:
        if os.path.exists(os.path.join(JOBS, 'QUIT')):
            log('SERVER: QUIT file found, exiting')
            break
        jobs = sorted(f for f in os.listdir(JOBS) if f.endswith('.json'))
        if not jobs:
            if time.time() - run.last_status > 5:
                run.status('idle')
            time.sleep(2)
            continue
        jf = os.path.join(JOBS, jobs[0])
        try:
            with open(jf, encoding='utf-8') as f:
                job = validate(json.load(f))
        except Exception as e:
            log(f'JOB {jobs[0]} rejected: {e}')
            os.replace(jf, jf + '.rejected')
            continue
        k32.SetThreadExecutionState(0x80000003)  # keep system and display awake while reading
        outcome = run.run_job(jobs[0], job)
        k32.SetThreadExecutionState(0x80000000)
        with open(jf + '.result.txt', 'w', encoding='utf-8') as f:
            f.write(outcome + '\n')
        os.replace(jf, jf + '.done')
        stop = os.path.join(JOBS, 'STOP')
        if os.path.exists(stop):
            os.remove(stop)
        run.status('idle')
        if outcome.startswith('DEVICE GONE'):
            log('SERVER: disk is gone, exiting')
            break


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        log('SERVER: interrupted (Ctrl+C)')
    except Exception as e:
        log(f'SERVER: crashed: {e!r}')
        time.sleep(60)
