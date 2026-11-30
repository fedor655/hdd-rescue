#!/usr/bin/env python3
"""Make a readdisk.py job from a TSV of byte ranges (start<TAB>length[<TAB>label]).

Ranges are aligned to 4 KiB, merged when closer than --gap bytes, sorted by position, and
split into a fast step plus a trim step with its own error budget.
Usage: python mkjob.py <ranges.tsv> <job.json> [--gap N] [--trim-errors N] [--max-errors N]
                       [--label TEXT] [--reverse]
"""
import argparse
import json

DISK = 750156374016
p = argparse.ArgumentParser()
p.add_argument('ranges')
p.add_argument('job')
p.add_argument('--gap', type=int, default=1 << 20)
p.add_argument('--trim-errors', type=int, default=30)
p.add_argument('--max-errors', type=int, default=60)
p.add_argument('--job-max-errors', type=int, default=120)
p.add_argument('--label', default='r')
p.add_argument('--reverse', action='store_true')
p.add_argument('--no-trim', action='store_true')
a = p.parse_args()

rs = []
with open(a.ranges, encoding='utf-8') as f:
    for line in f:
        parts = line.rstrip('\n').split('\t')
        if not parts[0].strip().isdigit():
            continue
        s, n = int(parts[0]), int(parts[1])
        lo, hi = s // 4096 * 4096, min(-(-(s + n) // 4096) * 4096, DISK)
        if hi > lo:
            rs.append([lo, hi])
rs.sort()
merged = []
for lo, hi in rs:
    if merged and lo - merged[-1][1] <= a.gap:
        merged[-1][1] = max(merged[-1][1], hi)
    else:
        merged.append([lo, hi])
ranges = [[lo, hi, f'{a.label}{i + 1}'] for i, (lo, hi) in enumerate(merged)]
steps = [{'phase': 'fast', 'ranges': ranges, 'reverse': a.reverse}]
if not a.no_trim:
    steps.append({'phase': 'trim', 'ranges': ranges, 'max_errors': a.trim_errors})
job = {'steps': steps, 'max_errors': a.max_errors, 'max_error_seconds': 900, 'max_slow_reads': 6,
       'slow_read_seconds': 25, 'job_max_errors': a.job_max_errors, 'job_max_error_seconds': 1800}
with open(a.job, 'w', encoding='utf-8') as f:
    json.dump(job, f)
print(f'{len(rs)} input ranges -> {len(merged)} merged, {sum(h - l for l, h in merged) / 1e6:.1f} MB to read')
