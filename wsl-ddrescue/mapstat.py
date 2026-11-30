import sys, os, re, datetime as dt

# Summarize a GNU ddrescue mapfile: + finished, ? non-tried, * non-trimmed, / non-scraped, - bad-sector
if len(sys.argv) < 2:
    sys.exit('usage: python mapstat.py <ddrescue mapfile>')
path = sys.argv[1]
names = {'+': 'rescued', '?': 'non-tried', '*': 'non-trimmed', '/': 'non-scraped', '-': 'bad-sector'}
tot = dict.fromkeys(names, 0)
areas = dict.fromkeys(names, 0)
cur = None
saved = None
with open(path, encoding='ascii', errors='replace') as f:
    for line in f:
        if line.startswith('# Current time:'):
            saved = line.split(':', 1)[1].strip()
        if line.startswith('#') or not line.strip():
            continue
        p = line.split()
        if cur is None and len(p) >= 2 and p[1] in '?*/-+FGfs':  # status line: pos status pass
            cur = (int(p[0], 16), p[1], p[2] if len(p) > 2 else '')
            continue
        if len(p) >= 3 and p[2] in names:
            tot[p[2]] += int(p[1], 16)
            areas[p[2]] += 1
size = sum(tot.values())
GB = 1e9
print(f"map saved: {saved} | pos {cur[0]/GB:.2f} GB ({100*cur[0]/size:.1f}%) phase '{cur[1]}' pass {cur[2]}")
print(f"rescued {tot['+']/GB:.2f} GB ({100*tot['+']/size:.2f}%) | non-tried {tot['?']/GB:.1f} GB | "
      f"non-trimmed {tot['*']/1e6:.1f} MB in {areas['*']} areas | non-scraped {tot['/']/1e6:.1f} MB | "
      f"bad {tot['-']/1e3:.1f} kB")
