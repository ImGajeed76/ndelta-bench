"""Fetch benchmark sets from their origins by manifest (MANIFEST.md) and write bench.py-style corpora.

Every file is downloaded once into CORPUS/.store/<sha256> and checked: sha256 and size where the manifest gives
them, and the archive's published digests before a member is taken out of it. Cases are then written as hard
links: CORPUS/<set>/<kind>/<name>/<version>, with SOURCE.toml (origin, sha256, size, split) and CORPUS/<set>/SET.json.
Nothing is substituted: a file that fails is reported (CORPUS/.fetch/<set>.failed.json) and its case is left out;
the run carries on with the rest. Files whose sha256 was not known in advance (new content) are recorded in
CORPUS/.fetch/<set>.files.json with what was fetched. Downloads are never executed.

git origins on github.com come from raw.githubusercontent.com (the blob's exact bytes; GITHUB_TOKEN is sent if
set), falling back to a blobless `git fetch --depth=1 <commit>` + `git cat-file`; other hosts use git directly.
Hosts that ask for it are paced (Wikipedia/Commons 1 s, arXiv 3 s); the rest run JOBS at a time.

Usage: python3 -I fetch.py CORPUS MANIFEST.json... [--jobs 8] [--sample N] [--cases kind/name,...]
  --sample N: only N cases per set (fixed choice: the first N by sha256 of the case name), for dry runs.
Needs: python3 >= 3.11, git, and zstd on PATH for .tar.zst members. Exit 1 if any file failed."""
import concurrent.futures as cf, hashlib, io, json, os, re, subprocess, sys, tarfile, threading, time
import urllib.error, urllib.request, zipfile

UA = 'ndelta-final-bench/1 (+https://github.com/ImGajeed76/ndelta)'
PACE = {'wikipedia.org': 1.0, 'wikimedia.org': 1.0, 'arxiv.org': 3.0, 'export.arxiv.org': 3.0, 'snapshot.debian.org': 1.0}
args = [a for a in sys.argv[1:] if not a.startswith('--')]
opt = lambda k, d=None: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else d
ROOT = os.path.abspath(args[0]); MANIFESTS = args[1:]
JOBS = int(opt('--jobs', 8)); SAMPLE = int(opt('--sample', 0)) or None
ONLY = set(opt('--cases', '').split(',')) - {''}
for a in ('--jobs', '--sample', '--cases'):
    if a in sys.argv: MANIFESTS.remove(opt(a)) if opt(a) in MANIFESTS else None
os.environ['GIT_TERMINAL_PROMPT'] = '0'  # a vanished repo fails at once instead of asking for a login
STORE = os.path.join(ROOT, '.store'); LOG = os.path.join(ROOT, '.fetch'); GITC = os.path.join(ROOT, '.git-cache')
for d in (STORE, LOG, GITC): os.makedirs(d, exist_ok=True)
_pace_lock = threading.Lock(); _last = {}; _repo_locks = {}; _rl = threading.Lock()


class Bad(Exception):
    pass


def pace(url):
    host = url.split('/')[2]
    wait = next((s for h, s in PACE.items() if host.endswith(h)), 0)
    if not wait: return
    with _pace_lock:
        t = _last.get(host, 0) + wait - time.time()
        if t > 0: time.sleep(t)
        _last[host] = time.time()


def get(url, tries=4):
    headers = {'User-Agent': UA}
    if os.environ.get('GITHUB_TOKEN') and ('github.com' in url or 'githubusercontent.com' in url):
        headers['Authorization'] = 'Bearer ' + os.environ['GITHUB_TOKEN']
    for k in range(tries):
        pace(url)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=900) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (404, 410): raise Bad(f'HTTP {e.code} {url}')
            if k == tries - 1: raise Bad(f'HTTP {e.code} {url}')
            time.sleep(int(e.headers.get('Retry-After') or 0) or 5 * 2 ** k)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if k == tries - 1: raise Bad(f'{e} {url}')
            time.sleep(5 * 2 ** k)


def git_blob(o):
    repo = o['repo']; key = re.sub(r'[^A-Za-z0-9._-]', '_', repo.split('://')[-1])
    with _rl: lock = _repo_locks.setdefault(key, threading.Lock())
    with lock:
        d = os.path.join(GITC, key)
        if not os.path.isdir(os.path.join(d, '.git')):
            subprocess.run(['git', 'init', '-q', d], check=True)
            subprocess.run(['git', '-C', d, 'remote', 'add', 'origin', repo], check=True)
        have = subprocess.run(['git', '-C', d, 'cat-file', '-e', o['commit'] + '^{commit}'], capture_output=True).returncode == 0
        if not have:
            r = subprocess.run(['git', '-C', d, 'fetch', '-q', '--depth=1', '--filter=blob:none', 'origin', o['commit']],
                               capture_output=True, text=True)
            if r.returncode: raise Bad(f'git fetch {repo} {o["commit"]}: {r.stderr.strip()[-200:]}')
        r = subprocess.run(['git', '-C', d, 'cat-file', 'blob', f'{o["commit"]}:{o["path"]}'], capture_output=True)
        if r.returncode: raise Bad(f'git cat-file {repo} {o["commit"]}:{o["path"]}: {r.stderr.decode()[-200:]}')
        return r.stdout


def member(blob, name, member_name):
    if member_name == name and blob[:4] not in (b'PK\x03\x04', b'\x28\xb5\x2f\xfd') and blob[:2] not in (b'\x1f\x8b', b'BZ') and blob[:6] != b'\xfd7zXZ\x00':
        return blob  # the download is the file itself
    n = name.lower()
    if n.endswith(('.zip', '.jar', '.apk', '.whl', '.vsix', '.aar')) or blob[:4] == b'PK\x03\x04':
        z = zipfile.ZipFile(io.BytesIO(blob))
        found = [x for x in z.namelist() if x == member_name or x.endswith('/' + member_name)]
        found = [x for x in found if x.count('/') == min(f.count('/') for f in found)]
        if len(found) != 1: raise Bad(f'{name}: expected one {member_name}, got {found[:5]}')
        return z.read(found[0])
    if blob[:4] == b'\x28\xb5\x2f\xfd':  # zstd (.tar.zst, e.g. Arch packages): the zstd CLI
        blob = subprocess.run(['zstd', '-dcq', '--long=31', '--memory=2048MB'], input=blob, capture_output=True, check=True).stdout
    t = tarfile.open(fileobj=io.BytesIO(blob), mode='r:*')
    found = [m for m in t.getmembers() if m.isfile() and (m.name == member_name or m.name.endswith('/' + member_name))]
    if found: found = [m for m in found if m.name.count('/') == min(f.name.count('/') for f in found)]
    if len(found) != 1: raise Bad(f'{name}: expected one {member_name}, got {[m.name for m in found][:5]}')
    return t.extractfile(found[0]).read()


def fetch_bytes(f, files):
    o = f['origin']
    if o['kind'] == 'git':
        if o['repo'].startswith('https://github.com/'):
            repo = o['repo'].removeprefix('https://github.com/').removesuffix('.git')
            path = urllib.request.quote(o['path'])
            try:
                return get(f'https://raw.githubusercontent.com/{repo}/{o["commit"]}/{path}', tries=2)
            except Bad:
                pass  # deleted fork, renamed repo, LFS, rate limit: the git fallback
        return git_blob(o)
    if o['kind'] == 'url':
        blob = get(o['url'])
        if o.get('archive_size') is not None and len(blob) != o['archive_size']:
            raise Bad(f'archive size {len(blob)} != {o["archive_size"]}: {o["url"]}')
        for k, h in (('archive_sha256', hashlib.sha256), ('archive_sha1', hashlib.sha1)):
            if o.get(k) and h(blob).hexdigest() != o[k]:
                raise Bad(f'{k} {h(blob).hexdigest()} != {o[k]}: {o["url"]}')
        return member(blob, o['url'].split('?')[0].rsplit('/', 1)[-1], o['unpack']) if o.get('unpack') else blob
    if o['kind'] == 'derived':
        src = files[o['from']]; data = open(store_path(o['from'], src), 'rb').read()
        if o['op'] == 'gunzip':
            import gzip; return gzip.decompress(data)
        if o['op'] == 'xz-decompress':
            import lzma; return lzma.decompress(data)
        if o['op'].startswith('unpack:'):
            return member(data, 'derived', o['op'][7:])
    raise Bad(f'unknown origin {o}')


def store_path(fid, f):
    return os.path.join(STORE, f.get('sha256') or 'k-' + re.sub(r'[^A-Za-z0-9]', '', fid)[-40:])


def ensure(fid, f, files):
    p = store_path(fid, f)
    if os.path.exists(p) and (f.get('size') is None or os.path.getsize(p) == f['size']):
        return p, None
    if f['origin']['kind'] == 'derived':
        ensure(f['origin']['from'], files[f['origin']['from']], files)
    data = fetch_bytes(f, files)
    h = hashlib.sha256(data).hexdigest()
    if f.get('size') is not None and len(data) != f['size']: raise Bad(f'size {len(data)} != {f["size"]}')
    if f.get('sha256') and h != f['sha256']: raise Bad(f'sha256 {h} != {f["sha256"]}')
    tmp = p + f'.{threading.get_ident()}.part'
    with open(tmp, 'wb') as out: out.write(data)
    os.replace(tmp, p)
    return p, h


def toml_str(v):
    return '"' + str(v).replace('\\', '\\\\').replace('"', '\\"') + '"'


def main():
    total_bad = 0
    for mp in MANIFESTS:
        m = json.load(open(mp)); files = m['files']; name = m['set']
        cases = m['cases']
        if ONLY: cases = [c for c in cases if c['case'] in ONLY]
        if SAMPLE: cases = sorted(cases, key=lambda c: hashlib.sha256(c['case'].encode()).hexdigest())[:SAMPLE]
        need = {fid for c in cases for _, fid in c['versions']}
        print(f'{name}: {len(cases)} cases, {len(need)} files', flush=True)
        failed, got = {}, {}
        with cf.ThreadPoolExecutor(JOBS) as ex:
            futs = {ex.submit(ensure, fid, files[fid], files): fid for fid in need}
            for k, fu in enumerate(cf.as_completed(futs), 1):
                fid = futs[fu]
                try:
                    p, h = fu.result()
                    if not files[fid].get('sha256'): got[fid] = {'sha256': h or hashlib.sha256(open(p, 'rb').read()).hexdigest(),
                                                                'size': os.path.getsize(p), 'origin': files[fid]['origin']}
                except Exception as e:  # noqa: BLE001 (every failure is recorded, none stops the set)
                    failed[fid] = f'{type(e).__name__}: {e}'
                if k % 200 == 0: print(f'  {k}/{len(need)} files, {len(failed)} failed', flush=True)
        root = os.path.join(ROOT, name); ok = 0
        for c in cases:
            bad = [fid for _, fid in c['versions'] if fid in failed]
            if bad: continue
            d = os.path.join(root, c['case']); os.makedirs(d, exist_ok=True)
            lines = [f'set = {toml_str(name)}', f'split = {toml_str(c.get("split", m["split"]))}', f'layout = {toml_str(m["layout"])}']
            lines += [f'{k} = {json.dumps(v)}' for k, v in (c.get('meta') or {}).items()]
            for v, fid in c['versions']:
                f = files[fid]; src = store_path(fid, f); dst = os.path.join(d, v)
                if os.path.lexists(dst): os.remove(dst)
                os.link(src, dst)
                rec = got.get(fid, f)
                lines += ['', '[[version]]', f'version = {toml_str(v)}', f'file = {toml_str(v)}',
                          f'sha256 = {toml_str(rec["sha256"])}', f'size = {os.path.getsize(dst)}']
                lines += [f'origin_{k} = {json.dumps(x)}' for k, x in f['origin'].items() if x is not None]
            open(os.path.join(d, 'SOURCE.toml'), 'w').write('\n'.join(lines) + '\n')
            ok += 1
        json.dump({k: m[k] for k in ('format', 'set', 'split', 'layout', 'about')} | {'cases': ok, 'manifest': os.path.abspath(mp)},
                  open(os.path.join(root, 'SET.json') if os.path.isdir(root) else os.devnull, 'w'), indent=1)
        json.dump(got, open(os.path.join(LOG, f'{name}.files.json'), 'w'), indent=0)
        json.dump({fid: {'error': err, 'origin': files[fid]['origin'],
                         'cases': [c['case'] for c in cases if fid in dict(c['versions']).values()]} for fid, err in failed.items()},
                  open(os.path.join(LOG, f'{name}.failed.json'), 'w'), indent=1)
        print(f'{name}: {ok} of {len(cases)} cases written, {len(failed)} files failed'
              + (f' (see {LOG}/{name}.failed.json)' if failed else ''), flush=True)
        total_bad += len(failed)
    sys.exit(1 if total_bad else 0)


main()
