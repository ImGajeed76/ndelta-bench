"""Turn the raw measurements in data/ into the numbers behind the tables and charts."""
import collections, csv, io, json, math, os, statistics, subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KINDS = [  # set, name, what is in it
    ('fresh-source', 'Source code', '80 files from 40 GitHub projects, 5 versions each'),
    ('fresh-doc', 'Documents', '64 documentation files from 32 GitHub projects and 16 Wikipedia articles in different scripts, 5 versions each'),
    ('fresh-data', 'Data files', '80 JSON, CSV, YAML, XML and similar files from 40 GitHub projects, 5 versions each'),
    ('fresh-elf-x64', 'Linux programs', '20 x86-64 programs and libraries, 10 in C or C++ and 10 in Go, 3 releases each'),
    ('fresh-pe-x64', 'Windows programs (Go)', '12 x86-64 programs, all in Go, 3 releases each'),
    ('fresh-arm64', 'ARM programs (Go)', '10 Linux and 10 macOS programs for ARM64, all in Go, 3 releases each'),
    ('fresh-media-font', 'PDFs, fonts, images', '20 arXiv PDFs, 20 fonts and 20 Wikimedia images, 2 versions each'),
    ('fresh-zip-family', 'Apps and ZIP files', '15 Android apps, 4 JAR, 3 wheel, 3 VSIX and 3 Office files, and 2 ZIP files packed for this test, 2 versions each'),
    ('fresh-pkg-zst', 'zstd packages', '15 Arch Linux packages and 5 tarballs packed with zstd for this test, 2 or 3 versions each'),
    ('fresh-pkg-deb-tar', 'Debian packages and tarballs', '10 .deb, 10 .tar.gz and 10 .tar.xz files, 3 of the .tar.xz packed for this test, 2 versions each'),
]
SINGLE_CORE_TOOLS = {'xdelta3', 'bsdiff', 'brotli', 'zucchini'}
SPEEDS = [('1 Mbit/s', 1e6), ('10 Mbit/s', 1e7), ('100 Mbit/s', 1e8), ('1 Gbit/s', 1e9), ('10 Gbit/s', 1e10)]
Result = collections.namedtuple('Result', 'patch seconds memory')
Total = collections.namedtuple('Total', 'patch make apply make_memory apply_memory without_patch')


def rows(name):
    path = os.path.join(ROOT, 'data', name)
    try:
        from compression import zstd
        f = zstd.open(path, 'rt', newline='')
    except ImportError:  # Python before 3.14
        f = io.TextIOWrapper(subprocess.Popen(['zstd', '-dc', path], stdout=subprocess.PIPE).stdout, newline='')
    with f:
        yield from csv.DictReader(f)


def load(name):
    """Median of the runs that count -> {job: {step: Result or None if the tool could not do it}}."""
    runs, failed = collections.defaultdict(list), set()
    for r in rows(name):
        if r['counts'] == '0':
            continue
        job = (r['set'], r['case'], r['old'], r['new'], r['history'], r['history_step'], r['tool'], r['preset'], r['cores'])
        if r['status'] != 'ok':
            failed.add((job, r['step']))
        runs[job, r['step']].append((int(r['patch_bytes'] or 0), int(r['wall_ns'] or 0) / 1e9, int(r['max_rss_kib'] or 0)))
    out = collections.defaultdict(dict)
    for (job, step), v in runs.items():
        out[job][step] = (Result(v[0][0], statistics.median(x[1] for x in v), statistics.median(x[2] for x in v)), (job, step) not in failed)
    return out


class Pairs:
    """Totals of every tool over all file pairs of a set. A pair a tool cannot do is sent as a new file packed with
    zstd -19, plus the time of the failed try."""

    def __init__(self, jobs):
        self.jobs, self.files, self.sizes = jobs, {}, {}
        for kind, *_ in KINDS:
            with open(os.path.join(ROOT, 'files', f'{kind}.json')) as f:
                m = json.load(f)
            self.files[kind] = {(c['case'], v): sha for c in m['cases'] for v, sha in c['versions']}
        self.whole, self.pairs = {}, collections.defaultdict(set)
        for job in jobs:
            kind, case, old, new, history, _, tool, preset, cores = job
            if history or kind not in self.files:
                continue
            if tool == 'standalone':  # packed once per new file, whichever pair it came from
                self.whole[kind, self.files[kind][case, new], preset, cores] = jobs[job]
            else:
                self.pairs[kind].add((case, old, new))

    def packed(self, kind, pair, preset, cores):
        return self.whole[kind, self.files[kind][pair[0], pair[2]], preset, '1' if preset == 'xz-9e' else cores]

    def total(self, kind, tool, preset, cores):
        """None if the tool was not run on this set."""
        own = '1' if tool in SINGLE_CORE_TOOLS else cores
        patch = make = apply = 0
        make_memory, apply_memory, without, ran = [], [], 0, False
        for pair in sorted(self.pairs[kind]):
            job = self.jobs.get((kind, *pair, '', '', tool, preset, own)) if tool != 'standalone' else self.packed(kind, pair, preset, cores)
            made, done = (job or {}).get('encode'), (job or {}).get('decode')
            ran |= bool(job)
            if made and made[1] and done and done[1]:
                patch, make, apply = patch + made[0].patch, make + made[0].seconds, apply + done[0].seconds
                make_memory.append(made[0].memory)
                apply_memory.append(done[0].memory)
                continue
            without += 1
            packed = self.packed(kind, pair, 'zstd-19', cores)
            patch, make, apply = patch + packed['encode'][0].patch, make + packed['encode'][0].seconds, apply + packed['decode'][0].seconds
            make += made[0].seconds if made else 0
            if made and made[1]:
                patch, apply = patch + made[0].patch, apply + (done[0].seconds if done else 0)
        if not ran:
            return None
        return Total(patch, make, apply, statistics.median(make_memory), statistics.median(apply_memory), without)

    def new_bytes(self, kind, sizes):
        return sum(sizes[kind, pair[0], pair[2]] for pair in self.pairs[kind])


def new_sizes(name):
    return {(r['set'], r['case'], r['new']): int(r['new_bytes']) for r in rows(name) if not r['history']}


def all_totals(pairs):
    """{(set, tool, preset, cores): Total}"""
    tools = {(j[6], j[7]) for j in pairs.jobs if not j[4]}
    out = {}
    for kind, *_ in KINDS:
        for tool, preset in sorted(tools):
            for cores in ('1', '8'):
                t = pairs.total(kind, tool, preset, cores)
                if t:
                    out[kind, tool, preset, cores] = t
    return out


def geomean(v):
    v = list(v)
    return math.exp(sum(map(math.log, v)) / len(v))
