#!/usr/bin/env python3
"""Rebuild RESULTS.md and every chart from data/ and files/. Needs only Python 3.11+, and the zstd program before Python 3.14.

  python3 report/make_report.py
"""
import collections, math, os, statistics
import charts
import measurements as m

CHARTS = os.path.join(m.ROOT, 'charts')
NAMES = {'fast': 'fast', 'def': 'default', 'max': 'max', 'WD-ram': 'window', 'default': '', 'xz-9e': '', '-5-zstdhigh': '-5 --zstd-high',
         '-3-nocont': '-3 --no-containers', 'v2': '', '-q5': '-q5', '-q9': '-q9', '-q11': '-q11'}
CURVES = {'ndelta': ['-0', '-1', '-2', '-3', '-4', '-5', '-6'], 'zstd': ['-3', '-9', '-19', '-22'], 'hdiffz': ['fast', 'def', 'max'],
          'brotli': ['-q5', '-q9', '-q11'], 'xdelta3': ['fast', 'def', 'max'], 'bsdiff': ['default']}
ORDER = ['ndelta', 'zstd', 'hdiffz', 'brotli', 'xdelta3', 'bsdiff', 'zucchini', 'recompress']


# The charts per kind leave out settings that land on top of others. The tables have them all.
FEWER = {'ndelta': CURVES['ndelta'], 'zstd': ['-3', '-9', '-19'], 'hdiffz': ['fast', 'max'], 'brotli': ['-q11'], 'xdelta3': ['def'], 'bsdiff': ['default']}
FEWEST = {'ndelta': CURVES['ndelta'], 'zstd': ['-3', '-19'], 'hdiffz': ['max'], 'brotli': ['-q11'], 'bsdiff': ['default']}
PACKED = {'fresh-pkg-zst', 'fresh-pkg-deb-tar'}  # already compressed, so most tools end up at the same size


def full_name(tool, preset):
    if tool == 'standalone':
        return {'zstd-3': 'whole file, zstd -3', 'zstd-19': 'whole file, zstd -19', 'xz-9e': 'whole file, xz -9e'}[preset]
    return 'unpack, diff, repack' if tool == 'recompress' else f'{tool} {NAMES.get(preset, preset)}'.strip()


def tick(v):
    return f'{v:g}x' if v >= 1 else f'1/{round(1 / v)}'


def overview(totals):
    rel = {}
    for tool, presets in CURVES.items():
        for p in presets:
            r = [(totals[k, tool, p, '1'], totals[k, 'zstd', '-19', '1']) for k, *_ in m.KINDS]
            rel[tool, p] = [m.geomean(a[i] / b[i] for a, b in r) for i in range(3)]
    label = lambda tool, p: p if tool == 'ndelta' else full_name(tool, p)
    shown = {**CURVES, 'zstd': ['-3', '-9', '-19'], 'hdiffz': ['fast', 'max'], 'brotli': ['-q5', '-q11']}  # the others lie on top of these
    side = lambda i: {tool: [(label(tool, p), rel[tool, p][i], rel[tool, p][0]) for p in presets] for tool, presets in shown.items()}
    yt = [(v, f'{v:g}x') for v in (.4, .6, .8, 1, 1.2, 1.4, 1.6)]

    def body(svg, t):
        svg.text(24, 30, 'How small is the patch, and how long does it take?', 18, weight=600)
        svg.text(24, 50, 'All 10 kinds of files, each counted the same. Measured on one core. zstd -19 is 1x. Down is smaller, left is faster.', 12, t['soft'])
        svg.mark(30, 71, 'circle', t['own'], 5.5)
        svg.text(41, 75, 'ndelta, level 0 to 6', 12)
        svg.mark(178, 71, 'square', t['other'], 4.5)
        svg.text(188, 75, 'other tools', 12)
        common = dict(series=None, y_ticks=yt, y_range=(.4, 1.7))
        for x, heading, i, ticks, rng in ((64, 'Making the patch', 1, (.01, .1, 1, 10), (.008, 16)), (508, 'Applying the patch', 2, (.5, 1, 5, 10, 50), (.45, 62))):
            charts.tradeoff_panel(svg, t, x, 128, 388, 430, heading, 'Time, zstd -19 is 1x', 'Patch size',
                                  **{**common, 'series': side(i), 'x_ticks': [(v, tick(v)) for v in ticks], 'x_range': rng})
    charts.draw(CHARTS, 'overview', 920, 614, 'Patch size against time, all kinds of files',
                'ndelta levels compared with zstd, hdiffz, brotli, xdelta3 and bsdiff. The numbers are in RESULTS.md.', body)
    return rel


def per_kind(totals, pairs, sizes):
    for kind, name, _ in m.KINDS:
        n, new = len(pairs.pairs[kind]), pairs.new_bytes(kind, sizes)
        curves = {**(FEWEST if kind in PACKED else FEWER), **({'zucchini': ['xz-9e']} if (kind, 'zucchini', 'xz-9e', '1') in totals and not totals[kind, 'zucchini', 'xz-9e', '1'].without_patch else {}),
                  **({'recompress': ['v2']} if kind == 'fresh-pkg-zst' else {})}
        side = lambda f: {tool: [(p if tool == 'ndelta' else full_name(tool, p), getattr(totals[kind, tool, p, '1'], f) / n * 1000, totals[kind, tool, p, '1'].patch / new * 100)
                                 for p in ps] for tool, ps in curves.items()}
        sizes_pct = [z for pts in side('make').values() for *_, z in pts]
        top = max(sizes_pct) * 1.08
        step = next(s for s in (.2, .5, 1, 2, 5, 10, 20, 25) if top / s <= 7)
        yt = [(i * step, f'{i * step:g}%') for i in range(int(top / step) + 1)]

        def ticks(f):
            v = [a for pts in side(f).values() for _, a, _ in pts]
            lo, hi = min(v) / 1.5, max(v) * 1.9
            marks = [(10 ** e, f'{10 ** e:g} ms' if e < 3 else f'{10 ** (e - 3):g} s') for e in range(math.ceil(math.log10(lo)), math.floor(math.log10(hi)) + 1)]
            if len(marks) < 2:
                marks = sorted(marks + [(k * 10 ** e, f'{k * 10 ** e:g} ms' if k * 10 ** e < 1000 else f'{k * 10 ** e / 1000:g} s') for e in range(-1, 6) for k in (2, 5) if lo <= k * 10 ** e <= hi])
            return marks, (lo, hi)

        def body(svg, t):
            svg.text(24, 30, name, 18, weight=600)
            svg.text(24, 50, 'Average per file, one core. Patch size is a share of the new file. Down is smaller, left is faster. The table has all settings.', 12, t['soft'])
            for x, heading, f in ((64, 'Making the patch', 'make'), (508, 'Applying the patch', 'apply')):
                xt, rng = ticks(f)
                charts.tradeoff_panel(svg, t, x, 104, 388, 300, heading, 'Time per file', 'Patch size', side(f), xt, yt, rng, (0, top))
        charts.draw(CHARTS, kind.removeprefix('fresh-'), 920, 462, f'{name}: patch size against time', 'The numbers are in the table below the chart in RESULTS.md.', body)


def best_other(totals, kind):
    return min(((t.patch, tool, p) for (k, tool, p, c), t in totals.items() if k == kind and c == '1' and tool not in ('ndelta', 'standalone')))


def by_kind(totals):
    levels = ['-1', '-3', '-5', '-6']
    data = [(name, best_other(totals, kind), [totals[kind, 'ndelta', p, '1'].patch for p in levels]) for kind, name, _ in m.KINDS]

    def body(svg, t):
        x0, w, y0, row = 214, 492, 112, 34
        lo, hi = math.log2(.165), math.log2(3)
        X = lambda v: x0 + (math.log2(v) - lo) / (hi - lo) * w
        svg.text(24, 30, 'Patch size compared with the best other tool', 18, weight=600)
        svg.text(24, 50, 'For every kind of file, the other tool and setting with the smallest patches is the line at "same size". Left of it, ndelta is smaller.', 12, t['soft'])
        for i, p in enumerate(levels):
            svg.mark(222 + i * 92, 74, 'circle', t['levels'][i], 6)
            svg.text(233 + i * 92, 78, f'ndelta {p}', 12)
        bottom = y0 + row * len(data)
        for v, s in ((.25, '1/4'), (.5, 'half'), (.75, '3/4'), (1.5, '1.5x'), (2, 'double')):
            svg.line(X(v), y0, X(v), bottom, t['grid'])
            svg.text(X(v), bottom + 17, s, 11, t['soft'], 'middle')
        svg.line(X(1), y0 - 4, X(1), bottom, t['soft'], 1.5, '6 4')
        svg.text(X(1), bottom + 17, 'same size', 11, t['text'], 'middle', 600)
        svg.text(x0 + w + 24, y0 - 8, 'Best other tool', 11, t['soft'])
        for r, (name, (best, tool, preset), sizes) in enumerate(data):
            y = y0 + row * (r + .5)
            svg.text(x0 - 12, y + 4, name, 12.5, anchor='end')
            v = [X(s / best) for s in sizes]
            svg.line(min(v), y, max(v), y, t['axis'], 2)
            for i in range(len(v)):  # smaller on top, so equal values show as rings
                svg.mark(v[i], y, 'circle', t['levels'][i], 9 - 1.7 * i)
            svg.text(x0 + w + 24, y + 4, full_name(tool, preset), 12, t['soft'])
    charts.draw(CHARTS, 'by-kind', 920, 496, 'Patch size compared with the best other tool, by kind of file', 'The numbers are in RESULTS.md.', body)
    return data


def winners(totals, pairs, sizes, cores):
    """{'once' or 'many': [[(ndelta setting, its time, other, its time) per speed] per kind]}"""
    out = {'once': [], 'many': []}
    for kind, *_ in m.KINDS:
        choices = {(tool, p): t for (k, tool, p, c), t in totals.items() if k == kind and c == cores and p != '-3-nocont'}
        for mode, grid in out.items():
            line = []
            for _, bps in m.SPEEDS:
                time = {key: t.patch * 8 / bps + t.apply + (t.make if mode == 'once' else 0) for key, t in choices.items()}
                time['whole', ''] = pairs.new_bytes(kind, sizes) * 8 / bps
                own = min((v, k) for k, v in time.items() if k[0] == 'ndelta')
                other = min((v, k) for k, v in time.items() if k[0] != 'ndelta')
                line.append((own[1], own[0], other[1], other[0]))
            grid.append(line)
    return out


def grid_name(key):
    if key[0] == 'whole':
        return 'whole file'
    if key[0] == 'standalone':
        return 'no old file, ' + ('xz' if key[1].startswith('xz') else key[1].replace('-', ' -'))
    return 'repack' if key[0] == 'recompress' else full_name(*key)


def winner_charts(grids, cores):
    text = {'once': ('Which tool is fastest for sending one update?', 'Time to make the patch, send it and apply it, for all files of that kind together. {cores}.'),
            'many': ('Which tool is fastest when many people download the update?', 'Time to download the patch and apply it. The patch is made once, before. {cores}.')}
    suffix, note = ('', 'One core') if cores == '1' else ('-8-cores', 'Eight cores for the tools that can use them')
    for mode, (title, about) in text.items():
        about = about.format(cores=note)
        cells = [[(grid_name(own if a <= b else other) if not .9 <= a / b <= 1 / .9 else 'tie', f'ndelta {a / b:.2f}x' if a / b < 9.95 else f'ndelta {a / b:.0f}x', a / b) for own, a, other, b in line] for line in grids[mode]]

        def body(svg, t):
            svg.text(24, 30, title, 18, weight=600)
            svg.text(24, 50, about, 12, t['soft'])
            x = 24
            for color, s in ((t['win'][1], 'ndelta is faster'), (t['tie'], 'tie, less than 10% apart'), (t['lose'][1], 'another tool is faster')):
                svg.rect(x, 65, 14, 14, color, 3)
                svg.text(x + 20, 77, s, 12)
                x += 36 + len(s) * 6.6
            svg.text(24, 98, 'Bold is the fastest tool. Below it is ndelta\'s time as a multiple of the best other tool\'s: 0.8x means 20% less time. A stronger color is a bigger lead.', 11, t['soft'])
            charts.winner_grid(svg, t, 214, 134, 137, 36, [n for _, n, _ in m.KINDS], [n for n, _ in m.SPEEDS], cells)
        charts.draw(CHARTS, f'send-{mode}{suffix}', 920, 512, title, 'The numbers are in RESULTS.md.', body)


def history_totals(jobs):
    """{(set, tool, preset, history mode, cores): (bytes of all patches, seconds to make them, seconds to apply them)}"""
    out = collections.defaultdict(lambda: [0, 0.0, 0.0])
    for (kind, case, old, new, mode, _, tool, preset, cores), steps in jobs.items():
        if mode and mode != 'git_repack' and 'encode' in steps:
            t = out[kind, tool, preset, mode, cores]
            t[0] += steps['encode'][0].patch
            t[1] += steps['encode'][0].seconds
            t[2] += steps['decode'][0].seconds
    return out


def history_chart(hist, counts):
    pick = {'fresh-text-chains': ('45 text files, 30 versions each', [('ndelta', '-5', 'history16'), ('ndelta', '-3', 'history16'), ('ndelta', '-5', 'prev_only'), ('ndelta', '-3', 'prev_only'), ('ndelta', '-1', 'prev_only'),
                                  ('brotli', '-q11', 'joined16'), ('zstd', '-19', 'prev_only'), ('zstd', '-3', 'joined16'), ('hdiffz', 'max', 'joined16'), ('xdelta3', 'def', 'prev_only')]),
            'fresh-bin-chains': ('2 Go programs, 2 JAR files and 1 Arch package, 10 versions each', [('ndelta', '-5', 'prev_only'), ('ndelta', '-3', 'prev_only'), ('ndelta', '-1', 'prev_only'), ('hdiffz', 'max', 'prev_only'),
                                 ('zstd', '-19', 'prev_only'), ('zstd', '-3', 'prev_only'), ('xdelta3', 'def', 'prev_only'), ('hdiffz', 'fast', 'prev_only')])}

    def body(svg, t):
        svg.text(24, 30, 'How much space do the patches of a long history take?', 18, weight=600)
        svg.text(24, 50, 'Every version is stored as a patch against the version before it, or against up to 16 of them where noted. Other tools are shown the way that suits them better.', 12, t['soft'])
        y = 84
        for kind, (heading, want) in pick.items():
            data = sorted((hist[(kind, a, b, c, '1')][0] / counts[kind], a, full_name(a, b) + ('' if c == 'prev_only' else ', 16 versions')) for a, b, c in want)
            svg.text(24, y, f'{heading}: average patch', 14, weight=600)
            y += 12
            top = max(d[0] for d in data)
            for v, tool, name in data:
                svg.text(204, y + 14, name, 12, anchor='end')
                svg.rect(214, y + 3, max(3, v / top * 600), 15, t['own'] if tool == 'ndelta' else t['other'], 3)
                svg.rect(214, y + 3, 3, 15, t['own'] if tool == 'ndelta' else t['other'])
                svg.text(222 + v / top * 600, y + 15, f'{v / 1000:,.0f} KB' if v >= 1e4 else f'{v:,.0f} bytes', 11.5)
                y += 23
            y += 34
    charts.draw(CHARTS, 'histories', 920, 84 + 2 * 46 + 23 * sum(len(v[1]) for v in pick.values()) - 20, 'Average patch size in long histories', 'The numbers are in RESULTS.md.', body)


def repeat_chart(first, second):
    ratios = collections.defaultdict(list)
    for job, steps in second.items():
        for step, r in steps.items():
            a = first.get(job, {}).get(step)
            if a and a[1] and r[1] and a[0].seconds and step in ('encode', 'decode'):
                ratios[step, job[8]].append(r[0].seconds / a[0].seconds)
    q = lambda v, p: sorted(v)[min(len(v) - 1, int(p * len(v)))]
    lines = [('Making, 1 core', ('encode', '1')), ('Making, 8 cores', ('encode', '8')), ('Applying, 1 core', ('decode', '1')), ('Applying, 8 cores', ('decode', '8'))]
    stats = [(name, len(ratios[k]), statistics.median(ratios[k]), q(ratios[k], .1), q(ratios[k], .9), sum(.9 <= x <= 1 / .9 for x in ratios[k]) / len(ratios[k])) for name, k in lines]

    def body(svg, t):
        x0, w, y0, row = 150, 560, 88, 34
        X = lambda v: x0 + (v - .8) / .4 * w
        svg.text(24, 30, 'How much do the times change when measured again?', 18, weight=600)
        svg.text(24, 50, 'Second time divided by first time. The dot is the middle job, the line covers 80% of the jobs, the gray area is 10% in each direction.', 12, t['soft'])
        bottom = y0 + row * 4
        svg.rect(X(.9), y0, X(1 / .9) - X(.9), row * 4, t['band'])
        for v in (.8, .9, 1, 1.1, 1.2):
            svg.line(X(v), y0, X(v), bottom, t['grid'])
            svg.text(X(v), bottom + 17, 'same' if v == 1 else f'{(v - 1) * 100:+.0f}%', 11, t['soft'], 'middle')
        svg.text(x0 + w + 24, y0 - 8, 'Within 10%', 11, t['soft'])
        for i, (name, n, mid, lo, hi, near) in enumerate(stats):
            y = y0 + row * (i + .5)
            svg.text(x0 - 12, y + 4, name, 12.5, anchor='end')
            svg.line(X(max(lo, .8)), y, X(min(hi, 1.2)), y, t['own'], 3)
            svg.mark(X(mid), y, 'circle', t['own'], 6.5)
            svg.text(x0 + w + 24, y + 4, f'{near:.0%} of {n:,} jobs', 12, t['soft'])
    charts.draw(CHARTS, 'repeat', 920, 262, 'Second timing compared with the first', 'Details are in METHOD.md.', body)
    return stats


def amount(v):
    for size, unit in ((1e6, 'MB'), (1e3, 'KB')):
        if v >= size:
            return f'{v / size:.3g} {unit}' if v / size < 1000 else f'{v / size:,.0f} {unit}'
    return f'{v:.0f} bytes'


def duration(s):
    return f'{s * 1000:.2g} ms' if s < .01 else f'{s * 1000:.0f} ms' if s < 1 else f'{s:.3g} s'


def picture(name, alt):
    return (f'<picture>\n  <source media="(prefers-color-scheme: dark)" srcset="charts/{name}-dark.svg">\n'
            f'  <img src="charts/{name}-light.svg" alt="{alt}">\n</picture>\n')


def kind_table(totals, pairs, sizes, kind):
    n, new = len(pairs.pairs[kind]), pairs.new_bytes(kind, sizes)
    data = sorted((t.patch, tool, p) for (k, tool, p, c), t in totals.items() if k == kind and c == '1')
    out = ['| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |',
           '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    notes = []
    for patch, tool, p in data:
        a, b = totals[kind, tool, p, '1'], totals[kind, tool, p, '8']
        name = full_name(tool, p)
        if a.without_patch:
            name += f' ({n - a.without_patch} of {n})'
            notes.append(name)
        many = lambda x: 'same' if tool in m.SINGLE_CORE_TOOLS or p == 'xz-9e' and tool == 'standalone' else duration(x / n)
        cells = [f'**{name}**' if tool == 'ndelta' else name, f'{patch / new:.2%}', amount(patch / n), duration(a.make / n), many(b.make), duration(a.apply / n), many(b.apply),
                 amount(a.make_memory * 1024), amount(a.apply_memory * 1024)]
        out.append('| ' + ' | '.join(cells) + ' |')
    return out, bool(notes)


def results_page(totals, pairs, sizes, hist, counts):
    out = ['# Results', '', 'Generated from [`data/main.csv.zst`](data) with `python3 report/make_report.py`. See [README.md](README.md#limits-and-flaws) for limits and flaws.', '',
           'Patch size is total patch bytes divided by total new-file bytes. Times and average patch sizes are per-file averages; memory is the median across files. '
           'Timing differences under 10% count as ties; see [METHOD.md](METHOD.md#timing-repeatability).', '',
           'A count such as "(48 of 60)" means the tool handled 48 of the 60 files directly. Remaining files count as the new file packed standalone with zstd -19 so totals stay comparable.', '',
           'Contents: [all file types](#all-file-types), ' + ', '.join(f'[{name.lower() if name.split()[0] in ("Source", "Documents", "Data", "Apps") else name}](#{"".join(c for c in name.lower().replace(" ", "-") if c.isalnum() or c == "-")})' for _, name, _ in m.KINDS)
           + ', [long histories](#long-histories), [sending updates](#sending-updates)', '',
           '## All file types', '', picture('overview', 'Patch size against time for all file types'), picture('by-kind', 'Patch size compared with the best other tool')]
    for kind, name, about in m.KINDS:
        n, new = len(pairs.pairs[kind]), pairs.new_bytes(kind, sizes)
        table, partly = kind_table(totals, pairs, sizes, kind)
        out += [f'## {name}', '', f'{about}. {n} patches; average new file size is {amount(new / n)}.', '', picture(kind.removeprefix('fresh-'), f'{name}: patch size against time'),
                '<details>', '<summary>All tools and settings</summary>', '', *table, '', '</details>', '']
    out += ['## Long histories', '', 'Each version is encoded as a patch against earlier versions. Averages cover patches only and exclude the initial version.', '', picture('histories', 'Average patch size in long histories')]
    modes = {'prev_only': '1', 'history16': 'up to 16', 'joined16': 'up to 16, joined into one file'}
    for kind, title in (('fresh-text-chains', '45 text files with 30 versions each'), ('fresh-bin-chains', '2 Go programs, 2 JAR files and 1 Arch package with 10 versions each')):
        out += ['<details>', f'<summary>Table: {title}</summary>', '', '| Tool | Old versions used | Average patch | Make, 1 core | Apply, 1 core |', '|---|---|---:|---:|---:|']
        for (k, tool, p, mode, c), (patch, make, apply) in sorted(hist.items(), key=lambda x: x[1][0]):
            if k == kind and c == '1':
                name = full_name(tool, p)
                out.append(f'| {"**" + name + "**" if tool == "ndelta" else name} | {modes[mode]} | {amount(patch / counts[kind])} | {duration(make / counts[kind])} | {duration(apply / counts[kind])} |')
        out += ['', '</details>', '']
    out += ['## Sending updates', '', 'Calculated from patch size, tool speed, and link speed rather than measured on a network. Each cell compares the fastest ndelta setting against the fastest setting of any other tool. Details are in [METHOD.md](METHOD.md#sending-updates).', '']
    for name, alt in (('send-once', 'Fastest tool for sending one update, one core'), ('send-once-8-cores', 'Fastest tool for sending one update, eight cores'),
                      ('send-many', 'Fastest tool when many people download, one core'), ('send-many-8-cores', 'Fastest tool when many people download, eight cores')):
        out.append(picture(name, alt))
    with open(os.path.join(m.ROOT, 'RESULTS.md'), 'w') as f:
        f.write('\n'.join(out).rstrip() + '\n')


def compute():
    jobs = m.load('main.csv.zst')
    pairs, sizes = m.Pairs(jobs), m.new_sizes('main.csv.zst')
    return jobs, pairs, sizes, m.all_totals(pairs)


if __name__ == '__main__':
    os.makedirs(CHARTS, exist_ok=True)
    jobs, pairs, sizes, totals = compute()
    overview(totals)
    per_kind(totals, pairs, sizes)
    by_kind(totals)
    grids = {c: winners(totals, pairs, sizes, c) for c in ('1', '8')}
    for cores, g in grids.items():
        winner_charts(g, cores)
    hist = history_totals(jobs)
    counts = {k: len({(j[1], j[5]) for j in jobs if j[0] == k and j[4] == 'prev_only'}) for k in ('fresh-text-chains', 'fresh-bin-chains')}
    history_chart(hist, counts)
    results_page(totals, pairs, sizes, hist, counts)
    repeat_chart(jobs, m.load('second-timing.csv.zst'))
