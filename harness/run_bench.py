#!/usr/bin/env python3
"""run_bench.py: runs every job of the benchmark and writes each measurement to an SQLite database.

  - Delegated cgroup v2 hierarchy (DelegateSubgroup=supervisor) with readback verification
    and single attempt-wide leaf cgroup for multi-step wrappers
  - Persistent static C launcher (launcher.c) with startup gate (<2048 KiB RSS, <1.5 ms wall)
  - Binary SHA-256 verification against TOOLS.tsv at startup; MemAvailable >= 20 GiB admission guard
  - Resuming after a stop (required_attempts tracking, untimed designated.delta regeneration
    with mandatory SHA-256 verification, per-group chain resume)
  - Chains (launcher-only e2e_chain wall_ns, manifest split propagation, adaptive repeats,
    shuffled queue, corunners, tmpfs cleanup) + full layout='history' (hist15) support
  - Tier 3 disk isolation assertions (house=[0], cpu1=2, dual 5551 workqueue+writeback masks,
    RAM restoration check, strict posix_fadvise/mmap/mincore error propagation)
  - Clock anomaly (>1% off CCD steady clock) flagging + single automatic rerun
  - 5s telemetry sampler (RAPL/hwmon power, k10temp, AC online, platform_profile) with per-attempt pause gate
  - --case-list (mini-repro-30m.json), --split filter, balanced text+binary libmicro, and full/kit JSONL export

Usage:
  python3 -I run_bench.py --mode dry-run [--ram-dir /tmp/fb-dry] [--use-cgroup]
  python3 -I run_bench.py --mode snapshot --out results/machine-before.txt
  python3 -I run_bench.py --mode run --sets fresh-source,... --db results/bench.sqlite --ccd0 ... --ccd1 ... --house ... [--split heldout] [--case-list manifests/mini-repro-30m.json] [--phase-m-overlap]
  python3 -I run_bench.py --mode disk --db results/bench.sqlite --cpu1 2 --ccd1 16,18,20,22,24,26,28,30 --house 0
  python3 -I run_bench.py --mode libmicro --db results/bench.sqlite --cpu1 4 --house 0,2
  python3 -I run_bench.py --mode export-jsonl --db results/bench.sqlite --out results/export.jsonl
  (Heat soak, calibration (a)-(e), 8c->1c crosscheck, and Turbo spot-check live in calibrate.py.)
"""
import argparse, concurrent.futures as cf, ctypes, glob, hashlib, json, os, platform, queue, random, re, shutil, signal, socket, sqlite3, statistics, subprocess, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import toolmatrix as tm
import recompress_v2 as rcv2

FB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER_BIN = os.path.join(HERE, 'launcher')
NOOP_BIN = os.path.join(HERE, 'noop')
LIBMICRO_BIN = os.path.join(HERE, 'libmicro-bin')
CORPUS_DIR = os.path.join(FB, 'corpus')
DISK_DIR = os.path.join(FB, 'disk-tier')
MANIFEST_DIR = os.path.join(FB, 'manifests')
KIT_MANIFEST_DIR = os.path.join(FB, 'kit', 'manifests')
TOOLS_TSV_PATH = os.path.join(FB, 'tools-static', 'TOOLS.tsv')

SEED = 20261223
MIN_FREE_MEM_BYTES = 20 * (1 << 30)
CCD1_CPUS = list(range(16, 32, 2))
TIER1_DUP_CASES = {
    ('pairs-heldout', 'arm64/bat-b'),
    ('pairs-heldout', 'pe/fd-c'),
}
_libc = ctypes.CDLL('libc.so.6', use_errno=True)
_libc.posix_fadvise.argtypes = [ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_int]
_libc.posix_fadvise.restype = ctypes.c_int
_libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_longlong]
_libc.mmap.restype = ctypes.c_void_p
_libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
_libc.munmap.restype = ctypes.c_int
_libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_ubyte)]
_libc.mincore.restype = ctypes.c_int
POSIX_FADV_DONTNEED = 4
PROT_READ = 1
MAP_SHARED = 1
MAP_FAILED = ctypes.c_void_p(-1).value
_PAGE_SIZE = os.sysconf('SC_PAGE_SIZE')


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while chunk := f.read(4 << 20):
            h.update(chunk)
    return h.hexdigest()


def parse_cpus(s):
    out = []
    for part in re.split(r'[,\s]+', str(s).strip()):  # systemd prints sets space-separated, the kernel with commas
        if not part:
            continue
        if '-' in part:
            a, b = part.split('-', 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return sorted(set(out))


def read_nominal_mhz():
    try:
        return float(open('/sys/devices/system/cpu/cpu0/acpi_cppc/nominal_freq').read().strip())
    except Exception:
        return 3000.0


def read_actual_fixed_mhz(cpu=0):
    try:
        khz = int(open(f'/sys/devices/system/cpu/cpu{cpu}/cpufreq/scaling_max_freq').read().strip())
        return round(khz / 1000.0, 2)
    except Exception:
        return read_nominal_mhz()


def read_mem_available_bytes():
    for ln in open('/proc/meminfo'):
        if ln.startswith('MemAvailable:'):
            return int(ln.split()[1]) * 1024
    raise RuntimeError('MemAvailable missing from /proc/meminfo')


def cpus_to_hex_mask(cpus):
    mask = 0
    for c in cpus:
        mask |= (1 << int(c))
    return f'{mask:x}'


class MemReservation:
    """One admission guard for RAM and RAM-disk space, shared by every pair and chain worker.

    Running jobs' real use is already missing from MemAvailable, so counting their reservations too errs on the safe
    side. A job waits as long as others still hold memory; it only gives up when nothing is left to wait for.
    """
    def __init__(self, min_free_bytes=MIN_FREE_MEM_BYTES):
        self.min_free_bytes = min_free_bytes
        self._cond = threading.Condition()
        self._ram = self._tmpfs = 0

    def acquire(self, ram_bytes, tmpfs_bytes=0, ram_root=None, timeout_s=120.0):
        """Reserve headroom, blocking until it fits. Returns ram_bytes for the matching release()."""
        idle_since = time.monotonic()
        with self._cond:
            while True:
                free = read_mem_available_bytes() - self._ram - ram_bytes
                fits = free >= self.min_free_bytes
                if ram_root:
                    vfs = os.statvfs(ram_root)
                    fits = fits and vfs.f_bavail * vfs.f_frsize - self._tmpfs >= tmpfs_bytes
                if fits:
                    self._ram += ram_bytes
                    self._tmpfs += tmpfs_bytes
                    return ram_bytes
                if self._ram or self._tmpfs:
                    idle_since = time.monotonic()
                elif time.monotonic() - idle_since >= timeout_s:
                    raise RuntimeError(f'Not enough memory for a job: it needs {ram_bytes / 2**30:.1f} GiB RAM and '
                                       f'{tmpfs_bytes / 2**30:.1f} GiB RAM disk while keeping {self.min_free_bytes / 2**30:.0f} GiB free')
                self._cond.wait(timeout=0.5)

    def release(self, ram_bytes, tmpfs_bytes=0):
        with self._cond:
            self._ram -= ram_bytes
            self._tmpfs -= tmpfs_bytes
            self._cond.notify_all()


def verify_tools_tsv():
    """Verify every pinned binary's actual SHA-256 matches TOOLS.tsv."""
    if not os.path.exists(TOOLS_TSV_PATH):
        raise RuntimeError(f'Missing {TOOLS_TSV_PATH}')
    mismatches = []
    checked = 0
    for ln in open(TOOLS_TSV_PATH).read().splitlines()[1:]:
        if not ln.strip():
            continue
        parts = ln.split('\t')
        if len(parts) < 5:
            continue
        tool, _ver, _link, _flags, want_sha = parts[:5]
        path = tm.NDELTA if tool == 'ndelta' else os.path.join(tm.TBIN, tool)
        if not os.path.exists(path):
            mismatches.append(f'{tool}: missing {path}')
            continue
        got_sha = sha256_file(path)
        if got_sha != want_sha:
            mismatches.append(f'{tool}: sha256 {got_sha[:12]} != TOOLS.tsv {want_sha[:12]}')
        checked += 1
    if mismatches:
        raise RuntimeError('TOOLS.tsv binary verification FAILED:\n  ' + '\n  '.join(mismatches))
    return checked


def assert_machine_isolation(storage, house_cpus, work_cpus, ccd1_cpus=None, skip_assert=False):
    """Strictly assert fixed-clock machine preparation (SMT off, boost=0, swap off, locked freq,
    exact workqueue/writeback masks, systemd AllowedCPUs, and Tier 3 disk/RAM isolation).
    """
    if skip_assert:
        return
    # 1. SMT off, boost off, swap off
    smt = open('/sys/devices/system/cpu/smt/control').read().strip()
    if smt != 'off':
        raise RuntimeError(f'Fixed-clock run requires SMT off, got smt/control={smt!r}')
    boost_p = '/sys/devices/system/cpu/cpufreq/boost'
    if os.path.exists(boost_p):
        boost = open(boost_p).read().strip()
        if boost != '0':
            raise RuntimeError(f'Fixed-clock run requires cpufreq/boost=0, got {boost!r}')
    swaps = [l for l in open('/proc/swaps').read().splitlines()[1:] if l.strip()]
    if swaps:
        raise RuntimeError(f'Fixed-clock run requires swap off, active swaps: {swaps}')

    # 2. Locked identical min == max frequency across all job CPUs
    if ccd1_cpus and (sorted(ccd1_cpus) != CCD1_CPUS or set(work_cpus) & set(ccd1_cpus)):
        raise RuntimeError(f'8-core jobs need exactly CPUs {CCD1_CPUS} and none of the 1-core CPUs {work_cpus}, got {ccd1_cpus}')
    all_job_cpus = sorted(set(work_cpus) | set(ccd1_cpus or []))
    freqs = set()
    for c in all_job_cpus:
        mn = int(open(f'/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_min_freq').read().strip())
        mx = int(open(f'/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_max_freq').read().strip())
        if mn != mx:
            raise RuntimeError(f'CPU {c} frequency unlocked: min={mn} != max={mx}')
        freqs.add(mx)
    if len(freqs) > 1:
        raise RuntimeError(f'Inconsistent locked frequencies across job CPUs: {sorted(freqs)}')

    # 3. Disjoint CPU sets & exact workqueue/writeback masks + systemd AllowedCPUs
    if set(house_cpus) & set(all_job_cpus):
        raise RuntimeError(f'Housekeeping CPUs {house_cpus} overlap job CPUs {all_job_cpus}')
    read_mask = lambda p: open(p).read().strip().lower().replace(',', '').lstrip('0') or '0'
    wq = read_mask('/sys/devices/virtual/workqueue/cpumask')
    wb = read_mask('/sys/devices/virtual/workqueue/writeback/cpumask')
    want_house_set = sorted(house_cpus)
    for unit in ('system.slice', 'user.slice', 'init.scope'):
        out = subprocess.check_output(['systemctl', 'show', '-p', 'AllowedCPUs', unit], text=True).strip()
        val = out.split('=', 1)[-1].strip()
        if not val or parse_cpus(val) != want_house_set:
            raise RuntimeError(f'Fixed-clock run requires {unit} AllowedCPUs={want_house_set}, got {val!r}')

    if storage == 'disk':
        if house_cpus != [0]:
            raise RuntimeError(f'Tier 3 disk requires house_cpus==[0], got {house_cpus}')
        if work_cpus[:1] != [2]:
            raise RuntimeError(f'Tier 3 disk 1c worker requires CPU 2 (outside 5551), got {work_cpus}')
        if ccd1_cpus and (set(ccd1_cpus) & {0, 2}):
            raise RuntimeError(f'Tier 3 disk ccd1 overlaps house/cpu1: {ccd1_cpus}')
        if wq != '5551' or wb != '5551':
            raise RuntimeError(f'Tier 3 disk requires workqueue=5551 and writeback=5551, got wq={wq!r} wb={wb!r}')
    else:
        want_mask = cpus_to_hex_mask(house_cpus).lstrip('0') or '0'
        if wq == '5551' or wb == '5551':
            raise RuntimeError(f'RAM tier detected un-restored Tier 3 workqueue mask (wq={wq!r}, wb={wb!r}); restore {want_mask} first!')
        if wq != want_mask or wb != want_mask:
            raise RuntimeError(f'RAM tier requires workqueue & writeback cpumask={want_mask!r} (house={house_cpus}), got wq={wq!r} wb={wb!r}')


def evict_and_check_mincore(paths, max_retries=2):
    """Evict files via os.sync() + posix_fadvise(DONTNEED) and verify via mincore().

    Strictly propagates syscall errors: never returns 'cold' if fadvise, mmap, or mincore fails!
    Returns (resident_pages_before, cache_state) where cache_state in ('cold', 'partial_warm', 'error').
    """
    os.sync()
    for p in paths:
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            continue
        fd = os.open(p, os.O_RDONLY)
        try:
            rc = _libc.posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)
            if rc != 0:
                return -1, 'error'
        finally:
            os.close(fd)

    def count_resident():
        tot = 0
        chunk_sz = 256 * 1024 * 1024
        for p in paths:
            if not os.path.exists(p):
                return -1
            sz = os.path.getsize(p)
            if sz == 0:
                continue
            fd = os.open(p, os.O_RDONLY)
            try:
                off = 0
                while off < sz:
                    mlen = min(chunk_sz, sz - off)
                    npages = (mlen + _PAGE_SIZE - 1) // _PAGE_SIZE
                    addr = _libc.mmap(None, mlen, PROT_READ, MAP_SHARED, fd, off)
                    if addr == MAP_FAILED:
                        return -1
                    try:
                        vec = (ctypes.c_ubyte * npages)()
                        rc = _libc.mincore(addr, mlen, vec)
                        if rc != 0:
                            return -1
                        tot += sum(1 for b in vec if b & 1)
                    finally:
                        _libc.munmap(addr, mlen)
                    off += mlen
            finally:
                os.close(fd)
        return tot

    res = count_resident()
    if res < 0:
        return -1, 'error'
    retries = 0
    while res > 0 and retries < max_retries:
        os.sync()
        for p in paths:
            if os.path.exists(p) and os.path.getsize(p) > 0:
                fd = os.open(p, os.O_RDONLY)
                try:
                    rc = _libc.posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)
                    if rc != 0:
                        return -1, 'error'
                finally:
                    os.close(fd)
        res = count_resident()
        if res < 0:
            return -1, 'error'
        retries += 1
    return res, ('cold' if res == 0 else 'partial_warm')


# =============================================================================
# Cgroup v2 Manager (DelegateSubgroup=supervisor, strict readback)
# =============================================================================
class CgroupManager:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.root = None
        self.seq = 0
        self._lock = threading.Lock()
        if enabled:
            self._init_root()

    def _write_exact(self, path, text):
        with open(path, 'w') as f:
            f.write(text)

    def _init_root(self):
        rel = None
        for line in open('/proc/self/cgroup'):
            if line.startswith('0::'):
                rel = line.strip().split('0::', 1)[1].lstrip('/')
                break
        if not rel:
            raise RuntimeError('Cannot detect cgroup v2 path from /proc/self/cgroup')
        cur = os.path.join('/sys/fs/cgroup', rel)
        if os.path.basename(cur) == 'supervisor':
            self.root = os.path.dirname(cur)
            self._reap_stale(cur)
        else:
            self.root = cur
            sup = os.path.join(self.root, 'supervisor')
            os.makedirs(sup, exist_ok=True)
            self._write_exact(os.path.join(sup, 'cgroup.procs'), f'{os.getpid()}\n')

        ctrls = open(os.path.join(self.root, 'cgroup.controllers')).read().split()
        for req in ('cpuset', 'memory', 'pids'):
            if req not in ctrls:
                raise RuntimeError(f'Controller {req} missing in {self.root}/cgroup.controllers: {ctrls}')
        self._write_exact(os.path.join(self.root, 'cgroup.subtree_control'), '+cpuset +memory +pids\n')
        sub = open(os.path.join(self.root, 'cgroup.subtree_control')).read().split()
        for req in ('cpuset', 'memory', 'pids'):
            if req not in sub:
                raise RuntimeError(f'Controller {req} failed to enable in subtree_control: {sub}')

    def _reap_stale(self, sup):
        """End everything an earlier, crashed runner left in this unit: launchers beside us and commands still running in
        their leaves would otherwise compete with the resumed measurements on the same CPUs."""
        keep, pid = set(), os.getpid()
        while pid > 1:  # ourselves and the processes that started us
            keep.add(pid)
            pid = int(open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()[1])
        for _ in range(100):
            strays = [int(p) for p in open(os.path.join(sup, 'cgroup.procs')).read().split() if int(p) not in keep]
            for p in strays:
                try:
                    os.kill(p, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            leaves = [d.path for d in os.scandir(self.root) if d.is_dir() and d.path != sup]
            for leaf in leaves:
                self.remove_tree(leaf)
            if not strays and not leaves:
                return
            time.sleep(0.1)
        raise RuntimeError(f'Could not clear leftovers of an earlier run from {self.root}: pids {strays}, cgroups {leaves}')

    def remove_tree(self, leaf):
        try:
            self._write_exact(os.path.join(leaf, 'cgroup.kill'), '1\n')
            for d in os.scandir(leaf):
                if d.is_dir():
                    self.remove_tree(d.path)
            os.rmdir(leaf)
        except OSError:
            pass  # still exiting: the caller looks again

    def self_check(self, test_cpus):
        if not self.enabled:
            return
        mem_req = 2 * (1 << 30)
        parent = self.create_attempt_parent('selfcheck', test_cpus, mem_max_bytes=mem_req)
        child = '-'
        try:
            child = self.create_child_leaf(parent, 'cmd', test_cpus)
            eff = open(os.path.join(child, 'cpuset.cpus.effective')).read().strip()
            if parse_cpus(eff) != sorted(test_cpus):
                raise RuntimeError(f'cgroup selfcheck cpuset.cpus.effective={eff} != {test_cpus}')
            got_mem = open(os.path.join(parent, 'memory.max')).read().strip()
            if got_mem != str(mem_req):
                raise RuntimeError(f'cgroup selfcheck memory.max={got_mem} != {mem_req}')
            swap_p = os.path.join(parent, 'memory.swap.max')
            if os.path.exists(swap_p):
                got_swap = open(swap_p).read().strip()
                if got_swap != '0':
                    raise RuntimeError(f'cgroup selfcheck memory.swap.max={got_swap} != 0')
            if not os.path.exists(os.path.join(child, 'pids.peak')):
                raise RuntimeError('cgroup selfcheck missing child pids.peak')
            if not os.path.exists(os.path.join(parent, 'memory.events')):
                raise RuntimeError('cgroup selfcheck missing parent memory.events')
        finally:
            self.remove_leaf(child)
            self.remove_leaf(parent)

    def create_attempt_parent(self, tag, cpus, mem_max_bytes):
        """Create a memory-limited parent cgroup for one attempt, enabling nested per-command child leaves."""
        if not self.enabled:
            return '-'
        with self._lock:
            self.seq += 1
            name = f'att-{os.getpid()}-{tag}-{self.seq}'
        parent = os.path.join(self.root, name)
        os.makedirs(parent)
        cpu_str = ','.join(str(c) for c in sorted(cpus))
        self._write_exact(os.path.join(parent, 'cpuset.cpus'), cpu_str + '\n')
        self._write_exact(os.path.join(parent, 'memory.max'), f'{mem_max_bytes}\n')
        swap_p = os.path.join(parent, 'memory.swap.max')
        if os.path.exists(swap_p):
            self._write_exact(swap_p, '0\n')
        self._write_exact(os.path.join(parent, 'cgroup.subtree_control'), '+cpuset +memory +pids\n')
        return parent

    def create_child_leaf(self, parent, tag, cpus):
        """Create a fresh per-command leaf inside an attempt parent for exact command-specific pids.peak."""
        if not self.enabled or parent == '-':
            return '-'
        with self._lock:
            self.seq += 1
            name = f'cmd-{os.getpid()}-{tag}-{self.seq}'
        leaf = os.path.join(parent, name)
        os.makedirs(leaf)
        cpu_str = ','.join(str(c) for c in sorted(cpus))
        self._write_exact(os.path.join(leaf, 'cpuset.cpus'), cpu_str + '\n')
        return leaf

    def create_leaf(self, tag, cpus, mem_max_bytes):
        if not self.enabled:
            return '-'
        with self._lock:
            self.seq += 1
            name = f'job-{os.getpid()}-{tag}-{self.seq}'
        leaf = os.path.join(self.root, name)
        os.makedirs(leaf)
        cpu_str = ','.join(str(c) for c in sorted(cpus))
        self._write_exact(os.path.join(leaf, 'cpuset.cpus'), cpu_str + '\n')
        self._write_exact(os.path.join(leaf, 'memory.max'), f'{mem_max_bytes}\n')
        swap_p = os.path.join(leaf, 'memory.swap.max')
        if os.path.exists(swap_p):
            self._write_exact(swap_p, '0\n')
        return leaf

    def read_stats(self, leaf):
        empty = {'pids_peak': None, 'mem_peak': None, 'anon': None, 'file': None, 'shmem': None,
                 'high_events': 0, 'max_events': 0, 'oom_events': 0, 'oom_kill_events': 0, 'readable': False}
        if not self.enabled or leaf == '-' or not os.path.isdir(leaf):
            return empty
        def rint(fn):
            p = os.path.join(leaf, fn)
            try:
                v = open(p).read().strip()
                return int(v) if v.isdigit() else None
            except OSError:
                return None
        stat = {}
        try:
            for ln in open(os.path.join(leaf, 'memory.stat')):
                k, v = ln.split()
                stat[k] = int(v)
        except OSError:
            pass
        ev = {}
        try:
            for ln in open(os.path.join(leaf, 'memory.events')):
                k, v = ln.split()
                ev[k] = int(v)
        except OSError:
            pass
        return {
            'pids_peak': rint('pids.peak'),
            'mem_peak': rint('memory.peak'),
            'anon': stat.get('anon'),  # post-exit residual
            'file': stat.get('file'),
            'shmem': stat.get('shmem'),
            'high_events': ev.get('high', 0),
            'max_events': ev.get('max', 0),
            'oom_events': ev.get('oom', 0),
            'oom_kill_events': ev.get('oom_kill', 0),
            'readable': bool(ev) and rint('pids.peak') is not None,
        }

    def counter_problem(self, *stats):
        """A reason to reject a measurement whose task or memory counters could not be read, else None."""
        return 'cgroup_counters_unreadable' if self.enabled and not all(s['readable'] for s in stats) else None

    def remove_leaf(self, leaf):
        if not self.enabled or leaf == '-' or not os.path.isdir(leaf):
            return
        kill_p = os.path.join(leaf, 'cgroup.kill')
        if os.path.exists(kill_p):
            try:
                self._write_exact(kill_p, '1\n')
            except OSError:
                pass
        for _ in range(30):
            try:
                os.rmdir(leaf)
                return
            except OSError:
                time.sleep(0.01)


# =============================================================================
# Persistent C Launcher Client
# =============================================================================
class LauncherClient:
    def __init__(self, disable_thp=False):
        argv = [LAUNCHER_BIN, '-n'] if disable_thp else [LAUNCHER_BIN]
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.nominal_mhz = read_nominal_mhz()

    def run(self, argv, cpus, cg_path='-', timeout_ms=0, fresh='-', stdin='-', stdout='-', stderr='-', fsync_path='-', env_pairs=()):
        cpu_str = ','.join(str(c) for c in sorted(cpus)) if cpus else '-'
        fields = [
            cg_path, cpu_str, str(int(timeout_ms)), fresh, stdin, stdout, stderr, fsync_path,
            *env_pairs, '--', *argv,
        ]
        for x in fields:
            if '\t' in x or '\n' in x:
                raise ValueError(f'Forbidden whitespace in launcher field: {x!r}')
        self.proc.stdin.write('\t'.join(fields) + '\n')
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError('C launcher exited unexpectedly')
        code, to, wall_ns, pre_fsync_ns, rss_kib, ut_us, st_us, dref, ddel = map(int, line.split())
        eff_mhz = (self.nominal_mhz * ddel / dref) if dref > 0 else None
        return {
            'code': code,
            'timed_out': bool(to),
            'wall_ns': wall_ns,
            'pre_fsync_ns': pre_fsync_ns,
            'ru_maxrss_kib': rss_kib,
            'user_ns': ut_us * 1000,
            'sys_ns': st_us * 1000,
            'sum_dref': dref,
            'sum_ddel': ddel,
            'eff_mhz': eff_mhz,
        }

    def self_check(self, cpus, cg_mgr):
        walls, rsses = [], []
        for i in range(15):
            leaf = cg_mgr.create_leaf(f'sc{i}', cpus, 512 * 1024 * 1024)
            try:
                r = self.run([NOOP_BIN], cpus=cpus, cg_path=leaf, timeout_ms=5000)
                st = cg_mgr.read_stats(leaf)
            finally:
                cg_mgr.remove_leaf(leaf)
            if r['code'] != 0:
                raise RuntimeError(f'Launcher self-check noop exit {r["code"]}')
            if r['wall_ns'] != r['pre_fsync_ns']:
                raise RuntimeError(f'Launcher RAM timing leaked post-exit telemetry: wall={r["wall_ns"]} != pre={r["pre_fsync_ns"]}')
            if cg_mgr.enabled and (st['pids_peak'] is None or st['pids_peak'] < 1):
                raise RuntimeError(f'Cgroup pids.peak check failed on noop: {st}')
            walls.append(r['wall_ns'] / 1e6)
            rsses.append(r['ru_maxrss_kib'])
        med_ms = statistics.median(walls)
        max_rss = max(rsses)
        if max_rss >= 2048:
            raise RuntimeError(f'Launcher RSS self-check FAILED: max_rss={max_rss} KiB >= 2048 KiB')
        if med_ms >= 1.5:
            raise RuntimeError(f'Launcher wall self-check FAILED: median={med_ms:.3f} ms >= 1.5 ms')
        return med_ms, max_rss

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


# =============================================================================
# SQLite WAL Database
# =============================================================================
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS run (
    run_id TEXT PRIMARY KEY,
    started_utc TEXT NOT NULL,
    host TEXT,
    kernel TEXT,
    systemd_ver TEXT,
    fixed_mhz REAL,
    f_ccd0_mhz REAL,
    f_ccd1_mhz REAL,
    housekeeping_cpus TEXT,
    aslr_setting TEXT,
    launcher_rss_kib INTEGER,
    launcher_wall_ms REAL,
    shuffle_seed INTEGER,
    ndelta_commit TEXT,
    ndelta_sha256 TEXT,
    tools_tsv TEXT,
    prereg_git_hash TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS job (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    set_name TEXT NOT NULL,
    split TEXT NOT NULL,
    exposure_flags TEXT NOT NULL DEFAULT '',
    case_name TEXT NOT NULL,
    chain_mode TEXT NOT NULL DEFAULT '',
    chain_step INTEGER NOT NULL DEFAULT -1,
    base_ids TEXT NOT NULL,
    new_id TEXT NOT NULL,
    recovery_id TEXT NOT NULL DEFAULT '',
    base_bytes INTEGER NOT NULL,
    new_bytes INTEGER NOT NULL,
    tool TEXT NOT NULL,
    preset TEXT NOT NULL,
    budget TEXT NOT NULL,
    stage TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    required_attempts INTEGER NOT NULL DEFAULT 1,
    argv_json TEXT,
    cores TEXT,
    threads_requested INTEGER,
    pids_peak INTEGER,
    storage TEXT NOT NULL,
    cache_state TEXT NOT NULL,
    resident_pages_before INTEGER,
    delta_bytes INTEGER,
    delta_sha256 TEXT,
    patch_sha256_decoded TEXT,
    wall_ns INTEGER,
    pre_fsync_ns INTEGER,
    known_level_ns INTEGER,
    win_outer_ns INTEGER,
    rdiff_sig_bytes INTEGER,
    user_ns INTEGER,
    sys_ns INTEGER,
    ru_maxrss_kib INTEGER,
    cgroup_mem_peak_bytes INTEGER,
    cgroup_anon_bytes INTEGER,
    cgroup_file_bytes INTEGER,
    cgroup_shmem_bytes INTEGER,
    cgroup_high_events INTEGER,
    cgroup_max_events INTEGER,
    oom_events INTEGER,
    cgroup_oom_kill_events INTEGER,
    eff_mhz REAL,
    clock_anomaly INTEGER NOT NULL DEFAULT 0,
    corunners INTEGER,
    verified INTEGER,
    status TEXT NOT NULL,
    reason TEXT,
    utc_ts TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_job_key ON job (
    set_name, case_name, chain_mode, chain_step, base_ids, new_id, recovery_id, tool, preset, budget, stage
);

CREATE TABLE IF NOT EXISTS event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    utc_ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""


class BenchDB:
    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=60.0)
        self.conn.execute('PRAGMA journal_mode=WAL;')
        self.conn.execute('PRAGMA synchronous=NORMAL;')
        self.conn.execute('PRAGMA busy_timeout=60000;')
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()
        self._lock = threading.Lock()

    def record_run(self, row):
        with self._lock:
            cols = ','.join(row.keys())
            qs = ','.join('?' for _ in row)
            self.conn.execute(f'INSERT OR REPLACE INTO run ({cols}) VALUES ({qs})', list(row.values()))
            self.conn.commit()

    def record_job(self, row):
        defaults = {
            'required_attempts': 1, 'known_level_ns': None, 'win_outer_ns': None,
            'rdiff_sig_bytes': None, 'cgroup_high_events': 0, 'cgroup_max_events': 0,
            'cgroup_oom_kill_events': 0, 'clock_anomaly': 0,
        }
        full = {**defaults, **row}
        with self._lock:
            cols = ','.join(full.keys())
            qs = ','.join('?' for _ in full)
            self.conn.execute(f'INSERT INTO job ({cols}) VALUES ({qs})', list(full.values()))
            self.conn.commit()

    def record_event(self, run_id, kind, payload):
        with self._lock:
            self.conn.execute(
                'INSERT INTO event (run_id, utc_ts, kind, payload_json) VALUES (?, ?, ?, ?)',
                (run_id, time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), kind, json.dumps(payload)),
            )
            self.conn.commit()

    def pair_resume_state(self, set_name):
        """Return dict[(case, base_ids, new_id, tool, preset, budget)] -> state dict with exact repeat counts & designated sha.

        An attempt is complete when it is ok (and verified, for decode) and either it was clean or it already had
        its single rerun: `anom` covers an off-target clock and a partly warm disk cache.
        """
        with self._lock:
            cur = self.conn.execute(
                """SELECT case_name, base_ids, new_id, tool, preset, budget, stage, attempt, required_attempts,
                          status, delta_bytes, delta_sha256, verified, (clock_anomaly OR cache_state = 'partial_warm')
                   FROM job WHERE set_name = ? AND chain_mode = '' AND NOT """ + tm.VOID_ROW + ' ORDER BY id ASC',
                (set_name,),
            )
            st = {}
            for r in cur:
                k = r[:6]
                rec = st.setdefault(k, {
                    'enc_ok': set(), 'enc_att_n': {}, 'enc_req': None, 'enc_term': None,
                    'designated_sha': None, 'designated_bytes': None,
                    'dec_ok': set(), 'dec_att_n': {}, 'dec_req': None, 'dec_term': None,
                })
                stage, att, req, status, dbytes, dsha, ver, anom = r[6:]
                if stage == 'encode':
                    if status == 'ok':
                        rec['enc_att_n'][att] = rec['enc_att_n'].get(att, 0) + 1
                        if (not anom) or rec['enc_att_n'][att] >= 2:
                            rec['enc_ok'].add(att)
                        rec['enc_req'] = max(rec['enc_req'] or 0, req)
                        if rec['designated_sha'] is None and dsha:
                            rec['designated_sha'] = dsha
                            rec['designated_bytes'] = dbytes
                    else:
                        rec['enc_term'] = status
                elif stage == 'decode':
                    if status == 'ok' and ver == 1:
                        rec['dec_att_n'][att] = rec['dec_att_n'].get(att, 0) + 1
                        if (not anom) or rec['dec_att_n'][att] >= 2:
                            rec['dec_ok'].add(att)
                        rec['dec_req'] = max(rec['dec_req'] or 0, req)
                    else:
                        rec['dec_term'] = status
            return st

    def chain_resume_state(self, set_name):
        """Return dict[(case_name, chain_mode, tool, preset, budget)] -> granular step & recover state.

        Never purges verified step measurements on restart, and requires full required_attempts on
        every step (encode+decode) AND recover stage.
        """
        with self._lock:
            cur = self.conn.execute(
                """SELECT case_name, chain_mode, tool, preset, budget, chain_step, stage, attempt,
                          required_attempts, status, delta_bytes, delta_sha256, verified, clock_anomaly
                   FROM job WHERE set_name = ? AND chain_mode != '' AND NOT """ + tm.VOID_ROW + ' ORDER BY id ASC',
                (set_name,),
            )
            st = {}
            for r in cur:
                k = r[:5]
                rec = st.setdefault(k, {
                    'git_ok': False, 'term': None,
                    'step_enc_ok': {}, 'step_enc_n': {}, 'step_enc_req': {},
                    'step_sha': {}, 'step_bytes': {},
                    'step_dec_ok': {}, 'step_dec_n': {}, 'step_dec_req': {},
                    'rec_ok': set(), 'rec_n': {}, 'rec_req': None,
                })
                step, stage, att, req, status, dbytes, dsha, ver, anom = r[5:]
                if k[1] == 'git_repack':
                    if status == 'ok':
                        rec['git_ok'] = True
                    continue
                if status in ('tool_limit', 'policy_skip', 'unsupported', 'reconstruct_fail', 'timeout', 'oom', 'wrong_output', 'error'):
                    rec['term'] = status
                    continue
                if stage == 'encode' and status == 'ok':
                    n = rec['step_enc_n'].setdefault(step, {})
                    n[att] = n.get(att, 0) + 1
                    if (not anom) or n[att] >= 2:
                        rec['step_enc_ok'].setdefault(step, set()).add(att)
                    rec['step_enc_req'][step] = max(rec['step_enc_req'].get(step, 0), req or 1)
                    if step not in rec['step_sha'] and dsha:
                        rec['step_sha'][step] = dsha
                        rec['step_bytes'][step] = dbytes
                elif stage == 'decode' and status == 'ok' and ver == 1:
                    n = rec['step_dec_n'].setdefault(step, {})
                    n[att] = n.get(att, 0) + 1
                    if (not anom) or n[att] >= 2:
                        rec['step_dec_ok'].setdefault(step, set()).add(att)
                    rec['step_dec_req'][step] = max(rec['step_dec_req'].get(step, 0), req or 1)
                elif stage == 'recover' and status == 'ok' and ver == 1:
                    rec['rec_n'][att] = rec['rec_n'].get(att, 0) + 1
                    if (not anom) or rec['rec_n'][att] >= 2:
                        rec['rec_ok'].add(att)
                    rec['rec_req'] = max(rec['rec_req'] or 0, req or 1)
            return st

    def latest_calib_start(self, fixed_mhz=None, ccd0_cpus=None):
        """Newest calibration for this clock whose CCD0 cores include the requested ones, or None."""
        with self._lock:
            rows = self.conn.execute("SELECT payload_json FROM event WHERE kind='calib_start' ORDER BY id DESC").fetchall()
        for (pj,) in rows:
            d = json.loads(pj)
            if fixed_mhz is not None and abs(float(d.get('fixed_mhz') or 0) - float(fixed_mhz)) > 5.0:
                continue
            if ccd0_cpus is not None and not set(ccd0_cpus) <= set(d.get('ccd0_cpus') or ()):
                continue
            return d
        return None

    def campaign_differences(self, row, turbo=False):
        """Identity fields in which this run differs from what is already in the database. The clock is compared with
        runs that hold fixed-clock measurements only: stepping it down before the first one is part of calibration."""
        fields = ('ndelta_sha256', 'tools_tsv', 'prereg_git_hash')
        with self._lock:
            prev = self.conn.execute(f'SELECT {",".join(fields)} FROM run ORDER BY rowid DESC LIMIT 1').fetchone()
            clocks = {r[0] for r in self.conn.execute(
                "SELECT DISTINCT fixed_mhz FROM run WHERE run_id IN (SELECT DISTINCT run_id FROM job WHERE budget NOT LIKE '%turbo')")}
        diff = [f for f, v in zip(fields, prev or ()) if v != row[f]]
        if not turbo and clocks - {row['fixed_mhz']}:
            diff.append('fixed_mhz')
        return diff

    def close(self):
        self.conn.close()


# =============================================================================
# Environmental 5s Telemetry Sampler & Pause Gate
# =============================================================================
class TelemetrySampler:
    def __init__(self, db, run_id, pause_event, enforce_ac=True):
        self.db = db
        self.run_id = run_id
        self.pause_event = pause_event
        self.enforce_ac = enforce_ac
        self.pause_count = 0
        self._stop = threading.Event()
        self._initial_profile = self._read_profile()
        self._rapl_readable = self._read_rapl_uj() is not None
        if not self._rapl_readable:
            self.db.record_event(run_id, 'sensor_note', {'rapl': 'unreadable_as_unprivileged_user'})
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _read_profile(self):
        try:
            return open('/sys/firmware/acpi/platform_profile').read().strip()
        except OSError:
            return None

    def _read_ac_online(self):
        for p in sorted(glob.glob('/sys/class/power_supply/*/online')):
            try:
                t_p = os.path.join(os.path.dirname(p), 'type')
                if os.path.exists(t_p) and open(t_p).read().strip() == 'Mains':
                    return int(open(p).read().strip())
            except OSError:
                pass
        return None

    def _read_k10temp(self):
        for hw in glob.glob('/sys/class/hwmon/hwmon*'):
            try:
                if open(os.path.join(hw, 'name')).read().strip() == 'k10temp':
                    return int(open(os.path.join(hw, 'temp1_input')).read().strip()) / 1000.0
            except OSError:
                pass
        return None

    def _read_rapl_uj(self):
        for p in ('/sys/class/powercap/intel-rapl:0/energy_uj', '/sys/class/powercap/amd-rapl:0/energy_uj'):
            if os.path.exists(p):
                try:
                    return int(open(p).read().strip())
                except OSError:
                    pass
        return None

    def _read_hwmon_watts(self):
        # Strictly accept verified CPU package power hwmon drivers only (NEVER amdgpu / battery!)
        allowed = {'amd_energy', 'fam15h_power', 'zenpower', 'k10temp', 'coretemp', 'acpi_power_meter'}
        for hw in glob.glob('/sys/class/hwmon/hwmon*'):
            try:
                name_p = os.path.join(hw, 'name')
                if not os.path.exists(name_p):
                    continue
                drv = open(name_p).read().strip().lower()
                if drv not in allowed:
                    continue
                p_p = os.path.join(hw, 'power1_average')
                if os.path.exists(p_p):
                    return round(int(open(p_p).read().strip()) / 1e6, 2)
            except OSError:
                pass
        return None

    def check_now(self):
        """Immediate AC & profile check (called at startup so first 5s are never unguarded)."""
        if not self.enforce_ac:
            return
        ac = self._read_ac_online()
        prof = self._read_profile()
        bad_ac = (ac == 0)
        bad_prof = (self._initial_profile is not None and prof != self._initial_profile)
        if bad_ac or bad_prof:
            if not self.pause_event.is_set():
                self.pause_event.set()
                self.pause_count += 1
                self.db.record_event(self.run_id, 'pause', {'reason': 'ac_loss' if bad_ac else f'profile_changed:{prof}'})
        elif self.pause_event.is_set():
            self.pause_event.clear()
            self.db.record_event(self.run_id, 'resume', {'reason': 'ac_and_profile_restored'})

    def start(self):
        self.check_now()
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=6)

    def _loop(self):
        prev_uj = self._read_rapl_uj()
        prev_t = time.monotonic()
        while not self._stop.wait(5.0):
            now = time.monotonic()
            uj = self._read_rapl_uj()
            watts = None
            if uj is not None and prev_uj is not None and uj >= prev_uj and now > prev_t:
                watts = round((uj - prev_uj) / 1e6 / (now - prev_t), 2)
            elif uj is None:
                watts = self._read_hwmon_watts()
            prev_uj, prev_t = uj, now
            payload = {
                'temp_c': self._read_k10temp(), 'pkg_watts': watts,
                'ac_online': self._read_ac_online(), 'platform_profile': self._read_profile(),
            }
            self.db.record_event(self.run_id, 'telemetry', payload)
            self.check_now()


# =============================================================================
# Manifest & Pair Expansion (bench, pairs, newest, adj_jump, history, chains)
# =============================================================================
def find_manifest(set_name):
    for d in (MANIFEST_DIR, KIT_MANIFEST_DIR):
        p = os.path.join(d, f'{set_name}.json')
        if os.path.exists(p):
            return p
    raise FileNotFoundError(f'No manifest found for set {set_name}')


def corpus_root_for_set(set_name):
    if set_name == 'tier3-disk':
        return os.path.join(DISK_DIR, 'tier3-disk')
    return os.path.join(CORPUS_DIR, set_name)


RESOLVED_DIGESTS_PATH = os.path.join(MANIFEST_DIR, 'resolved-digests.json')


def load_resolved_fetch_hashes(set_name):
    """Digests of files whose manifest entry has none, as fetched before the run."""
    return json.load(open(RESOLVED_DIGESTS_PATH))['sets'].get(set_name, {})


UNFETCHABLE_PATH = os.path.join(MANIFEST_DIR, 'unfetchable.json')


def unfetchable_cases(set_name):
    """Cases whose origin is gone, frozen before timing: left out of the run and listed in the report."""
    if not os.path.exists(UNFETCHABLE_PATH):
        return set()
    return set(json.load(open(UNFETCHABLE_PATH))['sets'].get(set_name, {}))


def registered_digests(set_name, manifest):
    """File id -> SHA-256 from the manifest, or from the frozen list for files whose hash was not known earlier."""
    resolved = load_resolved_fetch_hashes(set_name)
    out = {}
    for fid, fi in manifest['files'].items():
        sha = fi.get('sha256') or (resolved.get(fid) or {}).get('sha256')
        if sha:
            out[fid] = sha
    return out


def expand_pairs_from_manifest(set_name, storage='ram', max_cases=None, case_filter=None,
                               split_filter=None, allow_missing=False):
    """Expand a manifest into pair/history jobs and unique-NEW standalone jobs (deduplicated by split+new_sha)."""
    mp = find_manifest(set_name)
    m = json.load(open(mp))
    layout = m['layout']
    def_split = m.get('split', 'unknown')
    croot = corpus_root_for_set(set_name)
    files_meta = m.get('files', {})
    resolved = load_resolved_fetch_hashes(set_name)

    cases = m['cases']
    if case_filter is not None:
        cases = [c for c in cases if c['case'] in case_filter]
    if split_filter is not None:
        cases = [c for c in cases if c.get('split', def_split) == split_filter]
    gone = unfetchable_cases(set_name)
    cases = [c for c in cases if c['case'] not in gone]
    if max_cases is not None:
        cases = cases[:max_cases]

    pair_items = []
    unique_news = {}
    missing_cases = []

    for c in cases:
        cname = c['case']
        csplit = c.get('split', def_split)
        exp_flag = 'tuning_duplicate' if (set_name, cname) in TIER1_DUP_CASES else ''
        vers = c['versions']
        meta = c.get('meta') or {}

        # Verify all version files exist on disk and have independent registered digests
        vinfos = []
        ok_files = True
        for vname, fid in vers:
            p = os.path.join(croot, cname, vname)
            if not os.path.exists(p):
                ok_files = False
                break
            fi = files_meta.get(fid, {})
            sha = fi.get('sha256') or (resolved.get(fid) or {}).get('sha256')
            if not sha:
                raise RuntimeError(f'No registered SHA-256 for {set_name}/{cname}/{vname} (fid={fid})')
            sz = fi.get('size') if fi.get('size') is not None else os.path.getsize(p)
            vinfos.append((vname, p, sha, sz))
        if not ok_files:
            missing_cases.append(cname)
            continue

        if layout == 'chains':
            continue
        elif layout == 'history':
            # Multi-base history (hist15): all earlier versions oldest-first -> latest
            base_v = vinfos[:-1]
            nv_name, np, nsha, nsz = vinfos[-1]
            pair_items.append({
                'set_name': set_name, 'split': csplit, 'exposure_flags': exp_flag,
                'case_name': cname, 'layout': 'history', 'case_meta': meta,
                'base_id': ','.join(x[0] for x in base_v),
                'new_id': nv_name,
                'base_paths': [x[1] for x in base_v],
                'base_shas': [x[2] for x in base_v],
                'base_path': base_v[-1][1],
                'base_sha': base_v[-1][2],
                'new_path': np, 'new_sha': nsha,
                'base_bytes': sum(x[3] for x in base_v), 'new_bytes': nsz, 'storage': storage,
            })
            unique_news.setdefault((csplit, nsha), {
                'set_name': set_name, 'split': csplit, 'exposure_flags': exp_flag,
                'case_name': cname, 'new_id': nv_name, 'new_path': np,
                'new_sha': nsha, 'new_bytes': nsz, 'storage': storage,
            })
            continue
        elif layout == 'bench':
            nv = len(vers)
            if nv == 2:
                idx_pairs = [(0, 1)]
            elif nv == 3:
                idx_pairs = [(0, 1), (1, 2), (0, 2)]
            elif nv == 5:
                idx_pairs = [(1, 2), (2, 3), (3, 4), (0, 4)]
            else:
                idx_pairs = [(i, i + 1) for i in range(nv - 1)]
        elif layout in ('newest', 'pairs'):
            idx_pairs = [(len(vers) - 2, len(vers) - 1)]
        elif layout == 'adj_jump':
            vmap = {v: i for i, (v, _) in enumerate(vers)}
            idx_pairs = [(vmap[a], vmap[b]) for a, b in meta['pairs']]
        else:
            raise ValueError(f'Unsupported layout {layout} in {set_name}')

        for bi, ni in idx_pairs:
            bv, bp, bsha, bsz = vinfos[bi]
            nv_name, np, nsha, nsz = vinfos[ni]
            pair_items.append({
                'set_name': set_name, 'split': csplit, 'exposure_flags': exp_flag,
                'case_name': cname, 'layout': layout, 'case_meta': meta,
                'base_id': bv, 'new_id': nv_name,
                'base_path': bp, 'new_path': np, 'base_sha': bsha, 'new_sha': nsha,
                'base_bytes': bsz, 'new_bytes': nsz, 'storage': storage,
            })
            # Deduplicate standalone baselines by unique (split, new_sha)
            unique_news.setdefault((csplit, nsha), {
                'set_name': set_name, 'split': csplit, 'exposure_flags': exp_flag,
                'case_name': cname, 'new_id': nv_name, 'new_path': np,
                'new_sha': nsha, 'new_bytes': nsz, 'storage': storage,
            })

    if missing_cases and not allow_missing:
        raise FileNotFoundError(
            f'Set {set_name} is missing {len(missing_cases)}/{len(cases)} cases on disk (first 5: {missing_cases[:5]}). '
            f'Run kit/fetch.py or pass --allow-missing-tier1.'
        )
    if layout != 'chains' and len(cases) > 0 and len(pair_items) == 0 and not allow_missing:
        raise RuntimeError(f'Set {set_name} expanded to 0 pairs from {len(cases)} cases (layout={layout})!')
    return pair_items, list(unique_news.values()), missing_cases


# =============================================================================
# Core Stage Execution (Unified Status, Single Attempt Leaf Cgroup, Patch Retention)
# =============================================================================
_VERIFIED_STAGED = set()
_STAGED_LOCK = threading.Lock()


def stage_file_to_ram(src, ram_inputs_dir, expected_sha, suffix=''):
    dst = os.path.join(ram_inputs_dir, expected_sha + suffix)
    with _STAGED_LOCK:
        already_ok = (dst in _VERIFIED_STAGED and os.path.exists(dst))
    if already_ok:
        return dst
    if os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src):
        if sha256_file(dst) == expected_sha:
            with _STAGED_LOCK:
                _VERIFIED_STAGED.add(dst)
            return dst
    tmp = dst + f'.{threading.get_ident()}.tmp'
    shutil.copyfile(src, tmp)
    got = sha256_file(tmp)
    if got != expected_sha:
        os.remove(tmp)
        raise RuntimeError(f'SHA-256 mismatch staging {src}: got {got[:12]} != {expected_sha[:12]}')
    os.replace(tmp, dst)
    with _STAGED_LOCK:
        _VERIFIED_STAGED.add(dst)
    return dst


def adaptive_repeats(first_wall_ns, storage):
    if storage == 'disk':
        return 3
    ms = first_wall_ns / 1e6
    if ms < 200.0:
        return 5
    if ms < 10_000.0:
        return 3
    return 1


def classify_native_result(r, cg, tool, stage, err_p):
    """Single canonical status classifier used by single-step, multi-step wrappers, and chains."""
    if r['timed_out']:
        return 'timeout', 'timeout'
    if cg.get('oom_events', 0) > 0 or cg.get('oom_kill_events', 0) > 0 or r['code'] == 137:
        return 'oom', f'oom={cg.get("oom_events",0)}_kill={cg.get("oom_kill_events",0)}_rc={r["code"]}'
    if r.get('pids_violation'):
        return 'error', r['pids_violation']
    if r['code'] == 122:
        return 'error', 'fsync_durability_failed'
    if r['code'] in (123, 124, 125, 126, 127):
        return 'error', f'launcher_setup_or_exec_rc={r["code"]}'
    if r['code'] != 0:
        if tool == 'xdelta3' and stage == 'decode' and r['code'] == 2:
            return 'xdelta3_rc2', 'armored_safeguard_rc2'
        tail = open(err_p, errors='replace').read()[-240:].strip() if (err_p and os.path.exists(err_p)) else ''
        return 'error', f'rc={r["code"]} {tail}'.strip()
    return 'ok', ''


def execute_tool_attempt(launcher, cg_mgr, cpus, mem_max_bytes, tool, preset, stage, budget,
                         base_p, new_p, delta_p, out_p, base_sz, new_sz, work_dir,
                         storage, timeout_ms, pids_override=None, base_paths=None, parent_cg=None):
    """Run one attempt of encode or decode via C launcher inside ONE memory-limited attempt parent
    cgroup with fresh per-command child leaves for exact command-specific pids.peak.
    """
    core_b = tm.normalize_budget(budget)
    spec = tm.build_command(tool, preset, stage, budget, base_p, new_p, delta_p, out_p, base_sz, new_sz)
    fsync_p = (delta_p if stage == 'encode' else out_p) if storage == 'disk' else '-'
    err_p = os.path.join(work_dir, 'stderr.log')

    # Handle layout='history' (hist15) multi-base ndelta args
    if base_paths and len(base_paths) > 1 and tool == 'ndelta' and spec['kind'] == 'single':
        idx = spec['argv'].index(base_p)
        spec['argv'] = spec['argv'][:idx] + list(base_paths) + spec['argv'][idx + 1:]

    own_parent = (parent_cg is None)
    parent = cg_mgr.create_attempt_parent(f'{tool}', cpus, mem_max_bytes) if own_parent else parent_cg
    step_pids_max = 0
    pids_violation = None

    def run_native(argv, stdin='-', stdout='-', fresh='-', timeout_ms_sub=timeout_ms, pids_lim=1, fsync_sub='-'):
        nonlocal step_pids_max, pids_violation
        child = cg_mgr.create_child_leaf(parent, 'cmd', cpus)
        try:
            r = launcher.run(
                argv=argv, cpus=cpus, cg_path=child, timeout_ms=timeout_ms_sub,
                fresh=fresh, stdin=stdin, stdout=stdout, stderr=err_p, fsync_path=fsync_sub,
            )
            ch_st = cg_mgr.read_stats(child)
            par_st = cg_mgr.read_stats(parent)
        finally:
            cg_mgr.remove_leaf(child)
        # Merge exact per-command pids.peak with attempt-wide parent memory stats/events
        cg_st = {**par_st, 'pids_peak': ch_st['pids_peak']}
        r['cg'] = cg_st
        pp = ch_st.get('pids_peak')
        if pp is not None:
            step_pids_max = max(step_pids_max, pp)
        eff_lim = pids_override if pids_override is not None else pids_lim
        if pp is not None and eff_lim is not None and pp > eff_lim and not r['timed_out'] and r['code'] == 0:
            v = f'pids_peak={pp}_gt_limit={eff_lim}'
            r['pids_violation'] = v
            if pids_violation is None:
                pids_violation = v
        else:
            r['pids_violation'] = cg_mgr.counter_problem(ch_st, par_st)
        return r

    def final_parent_cg():
        par_st = cg_mgr.read_stats(parent)
        par_st['pids_peak'] = step_pids_max or par_st.get('pids_peak')
        return par_st

    try:
        if spec['kind'] == 'single':
            r = run_native(
                spec['argv'], stdin=spec['stdin'], stdout=spec['stdout'], fresh=spec['fresh'],
                timeout_ms_sub=timeout_ms, pids_lim=spec['pids_limit'], fsync_sub=fsync_p,
            )
            cg = r['cg']
            st, reason = classify_native_result(r, cg, tool, stage, err_p)
            return {
                'status': st, 'reason': reason, 'argv_json': json.dumps(spec['argv']),
                'threads_requested': spec['threads_req'], 'pids_peak': cg['pids_peak'],
                'wall_ns': r['wall_ns'], 'pre_fsync_ns': r['pre_fsync_ns'],
                'user_ns': r['user_ns'], 'sys_ns': r['sys_ns'], 'ru_maxrss_kib': r['ru_maxrss_kib'],
                'cg': cg, 'eff_mhz': r['eff_mhz'], 'sum_dref': r['sum_dref'], 'sum_ddel': r['sum_ddel'],
            }

        if spec['kind'] == 'zucchini':
            raw_p = os.path.join(work_dir, 'zuc.raw')
            try:
                if stage == 'encode':
                    a1 = [tm.ZUCCHINI, '-gen', base_p, new_p, raw_p]
                    r1 = run_native(a1, fresh=raw_p, pids_lim=2)
                    st1, rsn1 = classify_native_result(r1, r1['cg'], tool, stage, err_p)
                    if st1 != 'ok':
                        return {'status': st1, 'reason': f'zuc_gen:{rsn1}', 'argv_json': json.dumps([a1]), 'threads_requested': 1, 'pids_peak': r1['cg']['pids_peak'], 'wall_ns': r1['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'], 'user_ns': r1['user_ns'], 'sys_ns': r1['sys_ns'], 'ru_maxrss_kib': r1['ru_maxrss_kib'], 'cg': r1['cg'], 'eff_mhz': r1['eff_mhz'], 'sum_dref': r1['sum_dref'], 'sum_ddel': r1['sum_ddel']}
                    rem = max(1, timeout_ms - r1['wall_ns'] // 1_000_000) if timeout_ms else 0
                    if timeout_ms and r1['wall_ns'] // 1_000_000 >= timeout_ms:
                        return {'status': 'timeout', 'reason': 'zuc_deadline_after_step1', 'argv_json': json.dumps([a1]), 'threads_requested': 1, 'pids_peak': r1['cg']['pids_peak'], 'wall_ns': r1['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'], 'user_ns': r1['user_ns'], 'sys_ns': r1['sys_ns'], 'ru_maxrss_kib': r1['ru_maxrss_kib'], 'cg': r1['cg'], 'eff_mhz': r1['eff_mhz'], 'sum_dref': r1['sum_dref'], 'sum_ddel': r1['sum_ddel']}
                    a2 = [tm.XZ, '-T1', '-9e', '-c', raw_p]
                    r2 = run_native(a2, stdout=delta_p, fresh=delta_p, timeout_ms_sub=rem, pids_lim=1, fsync_sub=fsync_p)
                    st2, rsn2 = classify_native_result(r2, r2['cg'], tool, stage, err_p)
                else:
                    a1 = [tm.XZ, '-T1', '-d', '-c', delta_p]
                    r1 = run_native(a1, stdout=raw_p, fresh=raw_p, pids_lim=1)
                    st1, rsn1 = classify_native_result(r1, r1['cg'], tool, stage, err_p)
                    if st1 != 'ok':
                        return {'status': st1, 'reason': f'zuc_xz_dec:{rsn1}', 'argv_json': json.dumps([a1]), 'threads_requested': 1, 'pids_peak': r1['cg']['pids_peak'], 'wall_ns': r1['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'], 'user_ns': r1['user_ns'], 'sys_ns': r1['sys_ns'], 'ru_maxrss_kib': r1['ru_maxrss_kib'], 'cg': r1['cg'], 'eff_mhz': r1['eff_mhz'], 'sum_dref': r1['sum_dref'], 'sum_ddel': r1['sum_ddel']}
                    rem = max(1, timeout_ms - r1['wall_ns'] // 1_000_000) if timeout_ms else 0
                    if timeout_ms and r1['wall_ns'] // 1_000_000 >= timeout_ms:
                        return {'status': 'timeout', 'reason': 'zuc_dec_deadline_after_step1', 'argv_json': json.dumps([a1]), 'threads_requested': 1, 'pids_peak': r1['cg']['pids_peak'], 'wall_ns': r1['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'], 'user_ns': r1['user_ns'], 'sys_ns': r1['sys_ns'], 'ru_maxrss_kib': r1['ru_maxrss_kib'], 'cg': r1['cg'], 'eff_mhz': r1['eff_mhz'], 'sum_dref': r1['sum_dref'], 'sum_ddel': r1['sum_ddel']}
                    a2 = [tm.ZUCCHINI, '-apply', base_p, raw_p, out_p]
                    r2 = run_native(a2, fresh=out_p, timeout_ms_sub=rem, pids_lim=2, fsync_sub=fsync_p)
                    st2, rsn2 = classify_native_result(r2, r2['cg'], tool, stage, err_p)
                cg = final_parent_cg()
                dref, ddel = r1['sum_dref'] + r2['sum_dref'], r1['sum_ddel'] + r2['sum_ddel']
                eff = (launcher.nominal_mhz * ddel / dref) if dref > 0 else r2['eff_mhz']
                return {
                    'status': st2, 'reason': rsn2, 'argv_json': json.dumps([a1, a2]),
                    'threads_requested': 1, 'pids_peak': cg['pids_peak'],
                    'wall_ns': r1['wall_ns'] + r2['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'] + r2['pre_fsync_ns'],
                    'user_ns': r1['user_ns'] + r2['user_ns'], 'sys_ns': r1['sys_ns'] + r2['sys_ns'],
                    'ru_maxrss_kib': max(r1['ru_maxrss_kib'], r2['ru_maxrss_kib']), 'cg': cg, 'eff_mhz': eff,
                    'sum_dref': dref, 'sum_ddel': ddel,
                }
            finally:
                if os.path.exists(raw_p):
                    try: os.remove(raw_p)
                    except OSError: pass

        if spec['kind'] == 'rdiff':
            sig_p = os.path.join(work_dir, 'base.sig')
            try:
                if stage == 'encode':
                    a1 = [tm.RDIFF, 'signature', base_p, sig_p]
                    r1 = run_native(a1, fresh=sig_p, pids_lim=1)
                    st1, rsn1 = classify_native_result(r1, r1['cg'], tool, stage, err_p)
                    if st1 != 'ok':
                        return {'status': st1, 'reason': f'rdiff_sig:{rsn1}', 'argv_json': json.dumps([a1]), 'threads_requested': 1, 'pids_peak': r1['cg']['pids_peak'], 'wall_ns': r1['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'], 'user_ns': r1['user_ns'], 'sys_ns': r1['sys_ns'], 'ru_maxrss_kib': r1['ru_maxrss_kib'], 'cg': r1['cg'], 'eff_mhz': r1['eff_mhz'], 'sum_dref': r1['sum_dref'], 'sum_ddel': r1['sum_ddel']}
                    sig_bytes = os.path.getsize(sig_p)
                    rem = max(1, timeout_ms - r1['wall_ns'] // 1_000_000) if timeout_ms else 0
                    if timeout_ms and r1['wall_ns'] // 1_000_000 >= timeout_ms:
                        return {'status': 'timeout', 'reason': 'rdiff_deadline_after_sig', 'argv_json': json.dumps([a1]), 'threads_requested': 1, 'pids_peak': r1['cg']['pids_peak'], 'wall_ns': r1['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'], 'user_ns': r1['user_ns'], 'sys_ns': r1['sys_ns'], 'ru_maxrss_kib': r1['ru_maxrss_kib'], 'cg': r1['cg'], 'eff_mhz': r1['eff_mhz'], 'sum_dref': r1['sum_dref'], 'sum_ddel': r1['sum_ddel']}
                    a2 = [tm.RDIFF, 'delta', sig_p, new_p, delta_p]
                    r2 = run_native(a2, fresh=delta_p, timeout_ms_sub=rem, pids_lim=1, fsync_sub=fsync_p)
                    st2, rsn2 = classify_native_result(r2, r2['cg'], tool, stage, err_p)
                    cg = final_parent_cg()
                    dref, ddel = r1['sum_dref'] + r2['sum_dref'], r1['sum_ddel'] + r2['sum_ddel']
                    eff = (launcher.nominal_mhz * ddel / dref) if dref > 0 else r2['eff_mhz']
                    return {
                        'status': st2, 'reason': (rsn2 or f'sig_bytes={sig_bytes} sig_ns={r1["wall_ns"]} delta_ns={r2["wall_ns"]}'),
                        'rdiff_sig_bytes': sig_bytes, 'argv_json': json.dumps([a1, a2]),
                        'threads_requested': 1, 'pids_peak': cg['pids_peak'],
                        'wall_ns': r1['wall_ns'] + r2['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'] + r2['pre_fsync_ns'],
                        'user_ns': r1['user_ns'] + r2['user_ns'], 'sys_ns': r1['sys_ns'] + r2['sys_ns'],
                        'ru_maxrss_kib': max(r1['ru_maxrss_kib'], r2['ru_maxrss_kib']), 'cg': cg, 'eff_mhz': eff,
                        'sum_dref': dref, 'sum_ddel': ddel,
                    }
                else:
                    a1 = [tm.RDIFF, 'patch', base_p, delta_p, out_p]
                    r1 = run_native(a1, fresh=out_p, pids_lim=1, fsync_sub=fsync_p)
                    st1, rsn1 = classify_native_result(r1, r1['cg'], tool, stage, err_p)
                    cg = final_parent_cg()
                    return {
                        'status': st1, 'reason': rsn1, 'argv_json': json.dumps([a1]),
                        'threads_requested': 1, 'pids_peak': cg['pids_peak'],
                        'wall_ns': r1['wall_ns'], 'pre_fsync_ns': r1['pre_fsync_ns'],
                        'user_ns': r1['user_ns'], 'sys_ns': r1['sys_ns'], 'ru_maxrss_kib': r1['ru_maxrss_kib'],
                        'cg': cg, 'eff_mhz': r1['eff_mhz'], 'sum_dref': r1['sum_dref'], 'sum_ddel': r1['sum_ddel'],
                    }
            finally:
                if os.path.exists(sig_p):
                    try: os.remove(sig_p)
                    except OSError: pass

        if spec['kind'] == 'recompress':
            def rc_runner(argv, stdin='-', stdout='-', fresh='-', timeout_ms=timeout_ms, pids_lim=3):
                return run_native(argv, stdin=stdin, stdout=stdout, fresh=fresh, timeout_ms_sub=timeout_ms, pids_lim=pids_lim)
            if stage == 'encode':
                res = rcv2.run_encode(rc_runner, base_p, new_p, delta_p, work_dir, budget_8c=(core_b == '8c'), timeout_ms=timeout_ms)
            else:
                res = rcv2.run_decode(rc_runner, base_p, delta_p, out_p, work_dir, timeout_ms=timeout_ms)
            cg = final_parent_cg()
            dref, ddel = res.get('sum_dref', 0), res.get('sum_ddel', 0)
            eff = (launcher.nominal_mhz * ddel / dref) if dref > 0 else None
            st = res['status']
            reason = res.get('reason', '')
            if st == 'ok' and pids_violation:
                st, reason = 'error', pids_violation
            return {
                'status': st, 'reason': reason, 'argv_json': json.dumps(res.get('argv_list', [])),
                'threads_requested': spec['threads_req'], 'pids_peak': cg['pids_peak'],
                'wall_ns': res.get('wall_ns', 0), 'pre_fsync_ns': res.get('wall_ns', 0),
                'known_level_ns': res.get('known_level_ns'), 'win_outer_ns': res.get('win_outer_ns'),
                'user_ns': res.get('user_ns', 0), 'sys_ns': res.get('sys_ns', 0),
                'ru_maxrss_kib': res.get('ru_maxrss_kib', 0), 'cg': cg, 'eff_mhz': eff,
                'sum_dref': dref, 'sum_ddel': ddel,
            }

        raise ValueError(f'Unhandled kind {spec["kind"]}')
    finally:
        if own_parent:
            cg_mgr.remove_leaf(parent)


def _check_clock_anomaly(eff_mhz, target_mhz):
    """True when a job ran > 1% off its CCD's calibrated clock, or when the clock could not be read at all."""
    if target_mhz is None or target_mhz <= 0:
        return False
    if eff_mhz is None:
        return True
    return abs(eff_mhz / target_mhz - 1.0) > 0.01


MEM = MemReservation()


def estimate_job_bytes(tool, preset, base_sz, new_sz, mem_max):
    """Conservative (RAM + tmpfs) headroom for one job, capped by its memory.max.

    The largest per-byte users are suffix-sort matchers (bsdiff ~17x base, hdiffz -m ~9x base); the constant covers
    fixed windows and dictionaries (xz -9e ~700 MiB, zstd -22 / brotli large windows).
    """
    scratch = 12 * (base_sz + new_sz) if tool == 'recompress' else (base_sz + 3 * new_sz)
    est = int(1.5 * (1 << 30)) + 18 * base_sz + 4 * new_sz + scratch
    return min(est, mem_max), scratch


def empty_prior():
    return {'ok': set(), 'n': {}, 'req': None}


class JobCtx:
    """Everything the attempt engine needs that stays constant for one (case, tool, preset, budget) job."""
    def __init__(self, db, run_id, launcher, cg_mgr, cpus, tool, preset, budget, storage, mem_max, work_dir,
                 ident, corunners_fn, fixed_repeats=None, target_mhz=None, pause_event=None):
        self.db, self.run_id, self.launcher, self.cg_mgr = db, run_id, launcher, cg_mgr
        self.cpus, self.tool, self.preset, self.budget = cpus, tool, preset, budget
        self.storage, self.mem_max, self.work_dir = storage, mem_max, work_dir
        self.ident = ident  # set_name, split, exposure_flags, case_name, chain_mode
        self.corunners_fn, self.fixed_repeats = corunners_fn, fixed_repeats
        self.target_mhz, self.pause_event = target_mhz, pause_event
        core_b = tm.normalize_budget(budget)
        self.threads = 8 if core_b == '8c' else 1
        self.enc_timeout = tm.TIMEOUT_8C_ENC_MS if core_b == '8c' else tm.TIMEOUT_1C_ENC_MS
        self.dec_timeout = tm.TIMEOUT_DEC_MS

    def wait_unpaused(self):
        while self.pause_event is not None and self.pause_event.is_set():
            time.sleep(1)

    def record(self, step, stage, attempt, required, status, reason, r=None, cache_state=None, res_pages=0,
               delta_bytes=None, delta_sha=None, decoded_sha=None, verified=0, anom=0, argv_json=None):
        """Write one attempt row. `step` holds chain_step, base_ids, new_id, recovery_id, base_bytes, new_bytes."""
        r = r or {}
        cg = r.get('cg') or {}
        ran = bool(r)
        self.db.record_job({
            'run_id': self.run_id, **self.ident, **step,
            'tool': self.tool, 'preset': self.preset, 'budget': self.budget, 'stage': stage,
            'attempt': attempt, 'required_attempts': required,
            'argv_json': argv_json or r.get('argv_json') or '[]', 'cores': ','.join(map(str, self.cpus)),
            'threads_requested': r.get('threads_requested', 0), 'pids_peak': r.get('pids_peak') if ran else 0,
            'storage': self.storage, 'cache_state': cache_state or ('ram' if self.storage == 'ram' else 'cold'),
            'resident_pages_before': res_pages, 'delta_bytes': delta_bytes, 'delta_sha256': delta_sha,
            'patch_sha256_decoded': decoded_sha, 'wall_ns': r.get('wall_ns', 0), 'pre_fsync_ns': r.get('pre_fsync_ns', 0),
            'known_level_ns': r.get('known_level_ns'), 'win_outer_ns': r.get('win_outer_ns'),
            'rdiff_sig_bytes': r.get('rdiff_sig_bytes'), 'user_ns': r.get('user_ns', 0), 'sys_ns': r.get('sys_ns', 0),
            'ru_maxrss_kib': r.get('ru_maxrss_kib', 0), 'cgroup_mem_peak_bytes': cg.get('mem_peak'),
            'cgroup_anon_bytes': cg.get('anon'), 'cgroup_file_bytes': cg.get('file'),
            'cgroup_shmem_bytes': cg.get('shmem'), 'cgroup_high_events': cg.get('high_events', 0),
            'cgroup_max_events': cg.get('max_events', 0), 'oom_events': cg.get('oom_events', 0),
            'cgroup_oom_kill_events': cg.get('oom_kill_events', 0), 'eff_mhz': r.get('eff_mhz'),
            'clock_anomaly': anom, 'corunners': self.corunners_fn(), 'verified': verified,
            'status': status, 'reason': reason or '', 'utc_ts': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        })


def attempt_loop(ctx, step, stage, prior, once):
    """Run every missing attempt of one stage. `once(att, try_idx)` runs and verifies a single attempt.

    An attempt index is final after one clean try, or after its single rerun when the first try had an off-target
    clock or a partly warm disk cache. Resume uses the same rule, so persistent anomalies are not repeated forever.
    """
    learned = (prior['req'] is not None)
    n = ctx.fixed_repeats or prior['req'] or 1
    att = 0
    while att < n:
        att += 1
        if att in prior['ok']:
            continue
        for try_idx in range(min(prior['n'].get(att, 0), 1), 2):
            ctx.wait_unpaused()
            o = once(att, try_idx)
            ok = (o['status'] == 'ok')
            r = o.get('r') or {}
            if ok and not learned and ctx.fixed_repeats is None:
                n = adaptive_repeats(r['wall_ns'], ctx.storage)
                learned = True
            anom = int(ok and _check_clock_anomaly(r.get('eff_mhz'), ctx.target_mhz))
            retry = ok and try_idx == 0 and (anom or o.get('cache_state') == 'partial_warm')
            reason = o.get('reason') or ''
            if retry:
                reason = (reason + (' clock_anomaly_rerun' if anom else ' partial_warm_rerun')).strip()
            ctx.record(step, stage, att, n, o['status'], reason, r=o.get('r'), cache_state=o.get('cache_state'),
                       res_pages=o.get('res_pages', 0), delta_bytes=o.get('delta_bytes'), delta_sha=o.get('delta_sha'),
                       decoded_sha=o.get('decoded_sha'), verified=o.get('verified', 0), anom=anom)
            if not ok:
                return False
            if not retry:
                break
    return True


def prepare_cache(ctx, paths):
    """Evict inputs for the disk tier; returns (resident_pages, cache_state)."""
    if ctx.storage != 'disk':
        return 0, 'ram'
    res, state = evict_and_check_mincore(paths)
    for _ in range(3):
        if state != 'partial_warm':
            break
        time.sleep(1.0)
        res, state = evict_and_check_mincore(paths)
    return res, state


class StageJob:
    """Encode + decode of one (bases -> new) step with a single designated patch, shared by pairs and chains."""
    def __init__(self, ctx, step, base_p, new_p, base_sz, new_sz, base_sha, new_sha, delta_p, base_paths=None,
                 designated_sha=None, designated_bytes=None):
        self.ctx, self.step = ctx, step
        self.base_p, self.new_p, self.base_sz, self.new_sz = base_p, new_p, base_sz, new_sz
        self.base_sha, self.new_sha, self.delta_p = base_sha, new_sha, delta_p
        self.base_paths = base_paths if ctx.tool == 'ndelta' else None
        self.sha, self.bytes = designated_sha, designated_bytes

    def _exec(self, stage, delta_p, out_p, storage, timeout_ms):
        c = self.ctx
        return execute_tool_attempt(
            c.launcher, c.cg_mgr, c.cpus, c.mem_max, c.tool, c.preset, stage, c.budget,
            self.base_p, self.new_p, delta_p, out_p, self.base_sz, self.new_sz, c.work_dir, storage, timeout_ms,
            base_paths=self.base_paths,
        )

    def _encode_once(self, att, try_idx):
        c = self.ctx
        res_pages, cache_st = prepare_cache(c, [self.new_p] if c.tool == 'standalone' else [self.base_p, self.new_p])
        if cache_st == 'error':
            return {'status': 'error', 'reason': 'mincore_or_fadvise_failed', 'cache_state': 'error', 'res_pages': -1}
        d_path = f'{self.delta_p}.enc_{att}_{try_idx}'
        r = self._exec('encode', d_path, '-', c.storage, c.enc_timeout)
        out = {'status': r['status'], 'reason': r['reason'], 'r': r, 'cache_state': cache_st, 'res_pages': res_pages}
        try:
            if r['status'] != 'ok':
                return out
            if not os.path.exists(d_path):
                return {**out, 'status': 'error', 'reason': 'missing_delta_output'}
            d_sha, d_bytes = sha256_file(d_path), os.path.getsize(d_path)
            out.update(delta_sha=d_sha, delta_bytes=d_bytes)
            if self.sha is None:
                self.sha, self.bytes = d_sha, d_bytes
                os.replace(d_path, self.delta_p)
            elif d_sha != self.sha:
                div_out = f'{self.delta_p}.div.out'
                vr = self._exec('decode', d_path, div_out, 'ram', c.dec_timeout)
                good = (vr['status'] == 'ok' and os.path.exists(div_out) and sha256_file(div_out) == self.new_sha)
                if os.path.exists(div_out):
                    os.remove(div_out)
                if not good:
                    return {**out, 'status': 'wrong_output', 'reason': f'divergent_repeat_{att}_decode_failed'}
                out['reason'] = f'{out["reason"]} divergent_sha_verified:{d_sha[:12]}'.strip()
            return out
        finally:
            if os.path.exists(d_path):
                os.remove(d_path)

    def ensure_patch(self):
        """Make sure the designated patch is on disk with its recorded hash, re-encoding it untimed if needed."""
        c = self.ctx
        if self.sha is None:
            return False
        if os.path.exists(self.delta_p) and sha256_file(self.delta_p) == self.sha:
            return True
        c.wait_unpaused()
        vr = self._exec('encode', self.delta_p, '-', 'ram', c.enc_timeout)
        got = sha256_file(self.delta_p) if (vr['status'] == 'ok' and os.path.exists(self.delta_p)) else None
        if got == self.sha:
            return True
        c.record(self.step, 'decode', 0, 0, 'error', f'regen_delta_sha_mismatch:got={got}_want={self.sha}',
                 delta_bytes=self.bytes, delta_sha=self.sha, decoded_sha=got,
                 argv_json='["untimed_regen_designated_delta"]')
        return False

    def _decode_once(self, att, try_idx):
        c = self.ctx
        got_sha = sha256_file(self.delta_p) if os.path.exists(self.delta_p) else None
        base = {'delta_bytes': self.bytes, 'delta_sha': self.sha, 'decoded_sha': got_sha}
        if got_sha != self.sha:
            return {**base, 'status': 'error', 'reason': f'designated_patch_changed_before_decode:{got_sha}'}
        res_pages, cache_st = prepare_cache(c, [self.delta_p] if c.tool == 'standalone' else [self.base_p, self.delta_p])
        if cache_st == 'error':
            return {**base, 'status': 'error', 'reason': 'mincore_or_fadvise_failed_decode', 'cache_state': 'error', 'res_pages': -1}
        o_path = f'{self.delta_p}.dec_{att}_{try_idx}.out'
        r = self._exec('decode', self.delta_p, o_path, c.storage, c.dec_timeout)
        st, reason, verified = r['status'], r['reason'], 0
        if st == 'xdelta3_rc2':
            if self.base_sha == self.new_sha:
                st, verified, reason = 'ok', 1, 'xdelta3_armored_identical_noop_verified'
            else:
                st, reason = 'wrong_output', 'xdelta3_rc2_on_non_identical_input'
        elif st == 'ok':
            if os.path.exists(o_path) and sha256_file(o_path) == self.new_sha:
                verified = 1
            else:
                st, reason = 'wrong_output', 'sha256_mismatch_after_decode'
        if os.path.exists(o_path):
            os.remove(o_path)
        return {**base, 'status': st, 'reason': reason, 'r': r, 'verified': verified, 'cache_state': cache_st, 'res_pages': res_pages}

    def run(self, enc_prior, dec_prior):
        """Finish both stages; True only when every required attempt of both is final."""
        if not attempt_loop(self.ctx, self.step, 'encode', enc_prior, self._encode_once):
            return False
        if dec_prior['req'] is not None and len(dec_prior['ok']) >= dec_prior['req']:
            return True
        return self.ensure_patch() and attempt_loop(self.ctx, self.step, 'decode', dec_prior, self._decode_once)


def run_pair_tool_job(db, run_id, launcher, cg_mgr, cpus, job_item, tool, preset, budget,
                      ram_root, corunners_fn, fixed_repeats=None, resume_rec=None,
                      target_mhz=None, pause_event=None):
    """Run (or resume) encode + decode of one pair with adaptive repeats and SHA-256 verification."""
    storage = job_item['storage']
    base_sz, new_sz = job_item['base_bytes'], job_item['new_bytes']
    base_p, new_p = job_item['base_path'], job_item['new_path']
    base_paths = job_item.get('base_paths')
    joined = bool(base_paths and len(base_paths) > 1 and tool != 'ndelta')
    mem_max = (48 * 1024**3) if (storage == 'disk' or max(base_sz, new_sz) > 256 * 1024**2) else (16 * 1024**3)

    ident = {
        'set_name': job_item['set_name'], 'split': job_item['split'], 'exposure_flags': job_item['exposure_flags'],
        'case_name': job_item['case_name'], 'chain_mode': '',
    }
    step = {
        'chain_step': -1, 'base_ids': job_item['base_id'], 'new_id': job_item['new_id'], 'recovery_id': '',
        'base_bytes': base_sz, 'new_bytes': new_sz,
    }
    jtag = hashlib.sha1('|'.join((job_item['set_name'], job_item['case_name'], job_item['base_id'], job_item['new_id'], tool, preset, budget)).encode()).hexdigest()[:16]
    work_dir = os.path.join(DISK_DIR if storage == 'disk' else ram_root, 'work', jtag)
    ctx = JobCtx(db, run_id, launcher, cg_mgr, cpus, tool, preset, budget, storage, mem_max, work_dir, ident,
                 corunners_fn, fixed_repeats, target_mhz, pause_event)

    # A joined base is exactly the concatenation of its parts, so its limits are known before writing it.
    lim_st, lim_reason = tm.check_preflight_limit(tool, preset, base_sz, new_sz)
    if lim_st:
        if not (resume_rec and resume_rec.get('enc_term') == lim_st):
            ctx.record(step, 'encode', 0, 0, lim_st, lim_reason)
        return

    est, scratch = estimate_job_bytes(tool, preset, base_sz, new_sz, mem_max)
    held = MEM.acquire(est, scratch, None if storage == 'disk' else ram_root)
    try:
        os.makedirs(work_dir, exist_ok=True)
        if joined:
            base_p = os.path.join(work_dir, 'history_joined.base')
            join_files(base_paths, base_p)
        rr = resume_rec or {}
        sj = StageJob(ctx, step, base_p, new_p, base_sz, new_sz, job_item['base_sha'], job_item['new_sha'],
                      os.path.join(work_dir, 'designated.delta'), base_paths=base_paths,
                      designated_sha=rr.get('designated_sha'), designated_bytes=rr.get('designated_bytes'))
        sj.run({'ok': rr.get('enc_ok') or set(), 'n': rr.get('enc_att_n') or {}, 'req': rr.get('enc_req')},
               {'ok': rr.get('dec_ok') or set(), 'n': rr.get('dec_att_n') or {}, 'req': rr.get('dec_req')})
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        MEM.release(held, scratch)


def join_files(paths, dst):
    with open(dst, 'wb') as out:
        for p in paths:
            with open(p, 'rb') as f:
                shutil.copyfileobj(f, out, 4 << 20)


# =============================================================================
# Chain Runner
# =============================================================================
GIT_REPACK_CONFIG = (
    'commit.gpgsign=false', 'tag.gpgsign=false', 'core.autocrlf=false', 'core.attributesFile=/dev/null',
    'core.hooksPath=/dev/null', 'gc.auto=0', 'maintenance.auto=false', 'pack.threads=1',
)


def git_repack_sizes(ver_paths, extra_env=None):
    """Commit v0..vN into an empty repo, repack it, and return (pack_bytes, idx_bytes, git_version).

    The user's git configuration is shut out completely: signed commits alone added ~20% to these packs. One pack
    thread and fixed dates make the size reproducible (several threads split the delta window and cost git bytes).
    """
    with tempfile.TemporaryDirectory() as td:
        repo = os.path.join(td, 'repo')
        env = {k: v for k, v in {**os.environ, **(extra_env or {})}.items() if not k.startswith('GIT_')}
        env.update({
            'HOME': td, 'XDG_CONFIG_HOME': td, 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_SYSTEM': '/dev/null',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 'bench', 'GIT_AUTHOR_EMAIL': 'b@b',
            'GIT_COMMITTER_NAME': 'bench', 'GIT_COMMITTER_EMAIL': 'b@b',
        })
        cfg = [x for kv in GIT_REPACK_CONFIG for x in ('-c', kv)]

        def git(*a):
            subprocess.run(['git', *cfg, *a], check=True, env=env, capture_output=True)

        git('init', '-q', repo)
        for idx, vp in enumerate(ver_paths):
            env['GIT_AUTHOR_DATE'] = env['GIT_COMMITTER_DATE'] = f'{1_700_000_000 + idx * 60} +0000'
            shutil.copyfile(vp, os.path.join(repo, 'file'))
            git('-C', repo, 'add', '-f', 'file')
            git('-C', repo, 'commit', '-q', '-m', f'v{idx}', '--allow-empty')
        git('-C', repo, 'repack', '-a', '-d', '-f', '--window=250', '--depth=50', '-q')
        pack_dir = os.path.join(repo, '.git', 'objects', 'pack')
        size = lambda ext: sum(os.path.getsize(os.path.join(pack_dir, f)) for f in os.listdir(pack_dir) if f.endswith(ext))
        ver = subprocess.check_output(['git', '--version'], text=True, env=env).strip()
        return size('.pack'), size('.idx'), ver


def run_git_repack_baseline(ctx, step, ver_paths):
    argv = json.dumps(['git', 'repack', '-adf', '--window=250', '--depth=50', *GIT_REPACK_CONFIG])
    try:
        pack_sz, idx_sz, ver = git_repack_sizes(ver_paths)
    except (subprocess.CalledProcessError, OSError) as e:
        tail = (getattr(e, 'stderr', b'') or b'').decode(errors='replace')[-200:].strip()
        ctx.record(step, 'encode', 1, 1, 'error', f'git_failed:{e} {tail}', argv_json=argv)
        return
    ctx.record(step, 'encode', 1, 1, 'ok', f'pack_bytes={pack_sz} pack_plus_idx={pack_sz + idx_sz} size_only {ver}',
               delta_bytes=pack_sz, verified=1, argv_json=argv)


def recover_read_newest(ctx, v0_path, deltas, want_sha, threads):
    """ndelta's own chain read: one process, v0 plus every delta."""
    out_p, err_p = os.path.join(ctx.work_dir, 'recovered.out'), os.path.join(ctx.work_dir, 'rec_err.log')
    argv = [tm.NDELTA, 'decode', '--threads', str(threads), v0_path]
    for dp in deltas[:-1]:
        argv += ['-d', dp]
    argv += [deltas[-1], '-o', out_p]
    parent = ctx.cg_mgr.create_attempt_parent('rec', ctx.cpus, ctx.mem_max)
    child = '-'
    try:
        child = ctx.cg_mgr.create_child_leaf(parent, 'cmd', ctx.cpus)
        r = ctx.launcher.run(argv, cpus=ctx.cpus, cg_path=child, timeout_ms=ctx.dec_timeout, fresh=out_p, stderr=err_p)
        ch_st, par_st = ctx.cg_mgr.read_stats(child), ctx.cg_mgr.read_stats(parent)
        cg = {**par_st, 'pids_peak': ch_st['pids_peak']}
    finally:
        ctx.cg_mgr.remove_leaf(child)
        ctx.cg_mgr.remove_leaf(parent)
    plim = tm.pool_pids_limit(threads)
    over = cg['pids_peak'] is not None and plim is not None and cg['pids_peak'] > plim and not r['timed_out'] and r['code'] == 0
    r['pids_violation'] = f'pids_peak={cg["pids_peak"]}_gt_limit={plim}' if over else ctx.cg_mgr.counter_problem(ch_st, par_st)
    st, reason = classify_native_result(r, cg, 'ndelta', 'decode', err_p)
    verified = 0
    if st == 'ok':
        verified = int(os.path.exists(out_p) and sha256_file(out_p) == want_sha)
        if not verified:
            st, reason = 'wrong_output', 'read_newest_sha256_mismatch'
    if os.path.exists(out_p):
        os.remove(out_p)
    r.update(cg=cg, pids_peak=cg['pids_peak'], argv_json=json.dumps(argv), threads_requested=threads)
    return {'status': st, 'reason': reason, 'r': r, 'verified': verified}


def recover_sequential(ctx, vpaths, vszs, deltas, want_sha, joined, look, threads):
    """v0 -> v1 -> ... -> vN with one decoder process per step, all inside one memory-limited attempt.

    wall_ns sums the launcher's own times plus the timed joins; Python and cgroup set-up are not billed.
    """
    parent = ctx.cg_mgr.create_attempt_parent('rec', ctx.cpus, ctx.mem_max)
    tot = {'wall_ns': 0, 'user_ns': 0, 'sys_ns': 0, 'ru_maxrss_kib': 0, 'sum_dref': 0, 'sum_ddel': 0}
    pids, argvs, live = 0, [], [vpaths[0]]
    st, reason, verified = 'ok', '', 0

    def drop(p):
        if p != vpaths[0] and os.path.exists(p):
            os.remove(p)

    try:
        for k, dp in enumerate(deltas, 1):
            step_base = live[-1]
            if joined:
                step_base = os.path.join(ctx.work_dir, f'rec_joined_{k}')
                t0 = time.monotonic_ns()
                join_files(live[-look:], step_base)
                tot['wall_ns'] += time.monotonic_ns() - t0
            rem_ms = ctx.dec_timeout - tot['wall_ns'] // 1_000_000
            if rem_ms <= 0:
                st, reason = 'timeout', f'e2e_deadline_at_step_{k}'
                break
            nxt = os.path.join(ctx.work_dir, f'rec_step_{k}')
            r = execute_tool_attempt(
                ctx.launcher, ctx.cg_mgr, ctx.cpus, ctx.mem_max, ctx.tool, ctx.preset, 'decode', ctx.budget,
                step_base, vpaths[k], dp, nxt, os.path.getsize(step_base), vszs[k], ctx.work_dir, 'ram', rem_ms,
                parent_cg=parent,
            )
            if joined:
                os.remove(step_base)
            argvs.append(json.loads(r['argv_json']))
            for f in ('wall_ns', 'user_ns', 'sys_ns', 'sum_dref', 'sum_ddel'):
                tot[f] += r.get(f) or 0
            tot['ru_maxrss_kib'] = max(tot['ru_maxrss_kib'], r['ru_maxrss_kib'])
            pids = max(pids, r['pids_peak'] or 0)
            if r['status'] == 'xdelta3_rc2' and sha256_file(live[-1]) == sha256_file(vpaths[k]):
                shutil.copyfile(live[-1], nxt)
            elif r['status'] != 'ok' or not os.path.exists(nxt):
                st = r['status'] if r['status'] not in ('ok', 'xdelta3_rc2') else 'error'
                reason = r['reason'] or f'e2e_step_{k}_missing_output'
                break
            live.append(nxt)
            while len(live) > (look if joined else 1):
                drop(live.pop(0))
        if st == 'ok':
            verified = int(sha256_file(live[-1]) == want_sha)
            if not verified:
                st, reason = 'wrong_output', 'e2e_chain_sha256_mismatch'
        cg = {**ctx.cg_mgr.read_stats(parent), 'pids_peak': pids or None}
    finally:
        for p in live:
            drop(p)
        ctx.cg_mgr.remove_leaf(parent)
    eff = (ctx.launcher.nominal_mhz * tot['sum_ddel'] / tot['sum_dref']) if tot['sum_dref'] > 0 else None
    r = {**tot, 'pre_fsync_ns': tot['wall_ns'], 'cg': cg, 'pids_peak': pids or None, 'eff_mhz': eff,
         'argv_json': json.dumps(argvs), 'threads_requested': threads}
    return {'status': st, 'reason': reason, 'r': r, 'verified': verified}


def chain_group_done(rec, n_steps):
    """True when a chain group is terminal or has every required attempt of every step and of the recovery."""
    if rec is None:
        return False
    if rec['git_ok'] or rec['term']:
        return True
    full = lambda ok, req: req is not None and len(ok) >= req
    return (all(full(rec['step_enc_ok'].get(k, ()), rec['step_enc_req'].get(k)) and
                full(rec['step_dec_ok'].get(k, ()), rec['step_dec_req'].get(k)) for k in range(1, n_steps + 1))
            and full(rec['rec_ok'], rec['rec_req']))


CHAIN_LOOK = 16


def run_chain_case(db, run_id, launcher, cg_mgr, cpus, set_name, set_split, case_rec, digests,
                   budget, ram_root, corunners_fn, resume, is_bin_chain=False,
                   fixed_repeats=None, pause_event=None, target_mhz=None):
    """Run or resume every chain mode of one case. `digests` maps file id -> registered SHA-256;
    `resume` is db.chain_resume_state(set_name). Finished measurements are never deleted or repeated."""
    core_b = tm.normalize_budget(budget)
    cname = case_rec['case']
    split = case_rec.get('split', set_split)
    croot = corpus_root_for_set(set_name)
    n_steps = len(case_rec['versions']) - 1
    jobs = tm.chain_tool_modes(is_bin_chain, budget)
    random.Random(f'{SEED}|{set_name}|{cname}|{budget}').shuffle(jobs)
    jobs = [j for j in jobs if not chain_group_done(resume.get((cname, j[2], j[0], j[1], budget)), n_steps)]
    if not jobs:
        return

    ram_in = os.path.join(ram_root, 'inputs', set_name)
    os.makedirs(ram_in, exist_ok=True)
    srcs = [os.path.join(croot, cname, vn) for vn, _ in case_rec['versions']]
    stage_bytes = sum(os.path.getsize(p) for p in srcs)
    held = MEM.acquire(stage_bytes, stage_bytes, ram_root)
    try:
        vnames, vpaths, vshas = [], [], []
        for idx, (vn, fid) in enumerate(case_rec['versions']):
            sha = digests[fid]
            # zstd --patch-from refuses one path as both base and target, so consecutive identical versions differ in name
            suf = f'.v{idx}' if (vshas and sha == vshas[-1]) else ''
            vnames.append(vn); vshas.append(sha)
            vpaths.append(stage_file_to_ram(srcs[idx], ram_in, sha, suffix=suf))
    finally:
        MEM.release(held, stage_bytes)
    vszs = [os.path.getsize(p) for p in vpaths]
    mem_max = 16 * 1024**3
    threads = 8 if core_b == '8c' else 1

    for tool, preset, mode in jobs:
        rec = resume.get((cname, mode, tool, preset, budget)) or {}
        wdir = os.path.join(ram_root, 'work', 'chain_' + hashlib.sha1(f'{set_name}|{cname}|{tool}|{preset}|{mode}|{budget}'.encode()).hexdigest()[:14])
        ident = {'set_name': set_name, 'split': split, 'exposure_flags': '', 'case_name': cname, 'chain_mode': mode}
        ctx = JobCtx(db, run_id, launcher, cg_mgr, cpus, tool, preset, budget, 'ram', mem_max, wdir, ident,
                     corunners_fn, fixed_repeats, target_mhz, pause_event)
        if mode == 'git_repack':
            run_git_repack_baseline(ctx, {
                'chain_step': n_steps, 'base_ids': vnames[0], 'new_id': vnames[-1], 'recovery_id': '',
                'base_bytes': vszs[0], 'new_bytes': sum(vszs[1:]),
            }, vpaths)
            continue

        max_base = max(sum(vszs[max(0, k - CHAIN_LOOK):k]) if mode != 'prev_only' else vszs[k - 1] for k in range(1, n_steps + 1))
        est, scratch = estimate_job_bytes(tool, preset, max_base, max(vszs), mem_max)
        scratch += sum(vszs)
        held = MEM.acquire(est, scratch, ram_root)
        try:
            # Patches an interrupted run left behind stay if they are the recorded ones: an encoder that is not
            # deterministic could not make them again.
            os.makedirs(wdir, exist_ok=True)
            keep = {f'd_{k}.delta': sha for k, sha in rec.get('step_sha', {}).items()}
            for fn in os.listdir(wdir):
                if fn not in keep or sha256_file(os.path.join(wdir, fn)) != keep[fn]:
                    os.remove(os.path.join(wdir, fn))
            deltas, ok = [], True
            for k in range(1, n_steps + 1):
                idxs = [k - 1] if mode == 'prev_only' else list(range(max(0, k - CHAIN_LOOK), k))
                step = {
                    'chain_step': k, 'base_ids': ','.join(vnames[i] for i in idxs), 'new_id': vnames[k],
                    'recovery_id': '', 'base_bytes': sum(vszs[i] for i in idxs), 'new_bytes': vszs[k],
                }
                lim_st, lim_r = tm.check_preflight_limit(tool, preset, step['base_bytes'], vszs[k])
                if lim_st:
                    ctx.record(step, 'encode', 0, 0, lim_st, lim_r)
                    ok = False
                    break
                base_p, base_paths = vpaths[k - 1], None
                if mode == 'history16':
                    base_paths = [vpaths[i] for i in idxs]
                elif mode == 'joined16':
                    base_p = os.path.join(wdir, f'joined_{k}.base')
                    join_files([vpaths[i] for i in idxs], base_p)
                sj = StageJob(ctx, step, base_p, vpaths[k], step['base_bytes'], vszs[k], vshas[k - 1], vshas[k],
                              os.path.join(wdir, f'd_{k}.delta'), base_paths=base_paths,
                              designated_sha=rec.get('step_sha', {}).get(k), designated_bytes=rec.get('step_bytes', {}).get(k))
                pri = lambda s: {'ok': rec.get(f'step_{s}_ok', {}).get(k, set()), 'n': rec.get(f'step_{s}_n', {}).get(k, {}),
                                 'req': rec.get(f'step_{s}_req', {}).get(k)}
                ok = sj.run(pri('enc'), pri('dec')) and sj.ensure_patch()  # recovery needs every step's patch
                if mode == 'joined16':
                    os.remove(base_p)
                if not ok:
                    break
                deltas.append(sj.delta_p)
            if ok:
                tot_delta = sum(os.path.getsize(d) for d in deltas)
                step = {
                    'chain_step': n_steps, 'base_ids': vnames[0], 'new_id': vnames[-1],
                    'recovery_id': 'read_newest' if tool == 'ndelta' else 'e2e_chain',
                    'base_bytes': vszs[0], 'new_bytes': vszs[-1],
                }
                if tool == 'ndelta':
                    once = lambda a, t: recover_read_newest(ctx, vpaths[0], deltas, vshas[-1], threads)
                else:
                    once = lambda a, t: recover_sequential(ctx, vpaths, vszs, deltas, vshas[-1], mode == 'joined16', CHAIN_LOOK, threads)
                attempt_loop(ctx, step, 'recover', {'ok': rec.get('rec_ok') or set(), 'n': rec.get('rec_n') or {}, 'req': rec.get('rec_req')},
                             lambda a, t: {**once(a, t), 'delta_bytes': tot_delta})
        finally:
            shutil.rmtree(wdir, ignore_errors=True)
            MEM.release(held, scratch)


# =============================================================================
# Snapshot, Metadata, Export, Libmicro, Dry-Run, Main Dispatch
# =============================================================================
def snapshot_machine(out_path):
    lines = [f'=== machine snapshot {time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} ===']
    cmds = [
        ('uname', ['uname', '-a']),
        ('systemd', ['systemctl', '--version']),
        ('smt', ['cat', '/sys/devices/system/cpu/smt/control']),
        ('online', ['cat', '/sys/devices/system/cpu/online']),
        ('boost', ['cat', '/sys/devices/system/cpu/cpufreq/boost']),
        ('platform_profile', ['cat', '/sys/firmware/acpi/platform_profile']),
        ('aslr', ['cat', '/proc/sys/kernel/randomize_va_space']),
        ('nmi_watchdog', ['cat', '/proc/sys/kernel/nmi_watchdog']),
        ('wq_cpumask', ['cat', '/sys/devices/virtual/workqueue/cpumask']),
        ('wb_cpumask', ['cat', '/sys/devices/virtual/workqueue/writeback/cpumask']),
        ('irq_default', ['cat', '/proc/irq/default_smp_affinity']),
        ('swapon', ['swapon', '--show']),
        ('system_slice', ['systemctl', 'show', '-p', 'AllowedCPUs', 'system.slice']),
        ('user_slice', ['systemctl', 'show', '-p', 'AllowedCPUs', 'user.slice']),
        ('init_scope', ['systemctl', 'show', '-p', 'AllowedCPUs', 'init.scope']),
    ]
    for label, argv in cmds:
        r = subprocess.run(argv, capture_output=True, text=True)
        lines.append(f'[{label}]\n{(r.stdout or r.stderr).strip()}')
    freqs = []
    for i in range(32):
        p = f'/sys/devices/system/cpu/cpu{i}/cpufreq'
        if os.path.isdir(p):
            mn = open(os.path.join(p, 'scaling_min_freq')).read().strip()
            mx = open(os.path.join(p, 'scaling_max_freq')).read().strip()
            freqs.append(f'cpu{i}:{mn}-{mx}')
    lines.append('[cpufreq]\n' + ' '.join(freqs))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    open(out_path, 'w').write('\n'.join(lines) + '\n')
    print(f'[SNAPSHOT] wrote {out_path}')


PREREG_PATHS = ('orchestrator', 'manifests', 'kit', 'bin', 'tools-static')


def git_tree_state():
    """(revision, changed files) of everything that can affect a measurement: code, manifests and tools.

    The revision is the last commit that touched those folders, so notes and reports beside them can change freely."""
    def git(*a):
        return subprocess.run(['git', '-C', FB, *a], capture_output=True, text=True)
    top = git('rev-parse', '--show-toplevel')
    if top.returncode != 0 or os.path.realpath(top.stdout.strip()) != os.path.realpath(FB):
        return '', []
    rev = git('log', '-1', '--format=%H', '--', *PREREG_PATHS)
    return rev.stdout.strip(), [ln for ln in git('status', '--porcelain', '--', *PREREG_PATHS).stdout.splitlines() if ln]


def record_run_metadata(db, run_id, house_cpus, med_ms, max_rss, notes='', f_ccd0=None, f_ccd1=None,
                        require_prereg=False, freq_cpu=None, allow_campaign_change=False, turbo=False):
    """Record host, tools and revision. With require_prereg, refuse uncommitted code or manifests, and refuse to
    mix tool builds or revisions of this code inside one database."""
    verify_tools_tsv()
    nd_p = os.path.join(FB, 'bin', 'NDELTA.txt')
    nd_txt = open(nd_p).read() if os.path.exists(nd_p) else ''
    prereg, dirty = git_tree_state()
    if require_prereg:
        if not prereg:
            raise RuntimeError(f'No commit in {FB}: commit code and manifests first')
        if dirty:
            raise RuntimeError(f'{len(dirty)} uncommitted change(s) since the last commit: {dirty[:8]}')
    row = {
        'run_id': run_id,
        'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'host': socket.gethostname(),
        'kernel': platform.release(),
        'systemd_ver': subprocess.check_output(['systemctl', '--version'], text=True).splitlines()[0],
        'fixed_mhz': read_actual_fixed_mhz(freq_cpu if freq_cpu is not None else (house_cpus[0] if house_cpus else 0)),
        'f_ccd0_mhz': f_ccd0,
        'f_ccd1_mhz': f_ccd1,
        'housekeeping_cpus': ','.join(map(str, house_cpus)),
        'aslr_setting': open('/proc/sys/kernel/randomize_va_space').read().strip(),
        'launcher_rss_kib': max_rss,
        'launcher_wall_ms': round(med_ms, 4),
        'shuffle_seed': SEED,
        'ndelta_commit': next((l.split(' ', 1)[1].strip() for l in nd_txt.splitlines() if l.startswith('commit ')), ''),
        'ndelta_sha256': sha256_file(tm.NDELTA),
        'tools_tsv': open(TOOLS_TSV_PATH).read(),
        'prereg_git_hash': prereg + ('+dirty' if dirty else ''),
        'notes': notes,
    }
    if require_prereg:
        diff = db.campaign_differences(row, turbo)
        if diff and not allow_campaign_change:
            raise RuntimeError(f'Database already holds runs with a different {", ".join(diff)}; '
                               'use a new --db, or --allow-campaign-change to log and continue')
        if diff:
            db.record_event(run_id, 'campaign_change', {'changed': diff})
    db.record_run(row)


def export_jsonl(db_path, out_path):
    """Export every raw row, a failure ledger, and one summary record per pair in the kit's JSONL schema.

    Summary records use analyze.py's own validated attempt selection, so an export can never call a pair verified
    that the analysis rejects. Fields and units follow kit/fbbench.py (seconds, KiB).
    """
    import analyze as an
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    n_raw = n_fail = n_kit = 0
    with open(out_path, 'w') as out:
        for tbl in ('run', 'event', 'job'):
            for row in conn.execute(f'SELECT * FROM {tbl} ORDER BY rowid ASC'):
                out.write(json.dumps({'record_type': tbl, **dict(row)}) + '\n')
                n_raw += 1
    fail_p = out_path.removesuffix('.jsonl') + '.failures.jsonl'
    with open(fail_p, 'w') as fout:
        for row in conn.execute(f"SELECT *, {tm.VOID_ROW} AS void FROM job WHERE status != 'ok' ORDER BY id ASC"):
            fout.write(json.dumps(dict(row)) + '\n')
            n_fail += 1
    runs = {r['run_id']: dict(r) for r in conn.execute('SELECT * FROM run')}
    conn.close()

    versions = {}
    for ln in open(TOOLS_TSV_PATH).read().splitlines()[1:]:
        p = ln.split('\t')
        if len(p) >= 2:
            versions[p[0]] = p[1]
    collapsed = an.load_stage_records(db_path, keep_duplicates=True)
    keys = sorted({k[:-1] for k in collapsed})
    kit_p = out_path.removesuffix('.jsonl') + '.kit.jsonl'
    cpu_s = lambda x: (x['user_ns'] + x['sys_ns']) / 1e9
    with open(kit_p, 'w') as kout:
        for k in keys:
            enc, dec = collapsed.get((*k, 'encode')), collapsed.get((*k, 'decode'))
            st, reason, _, _ = an.resolve_pair_status(enc, dec)
            sname, split, cache_state, budget, case, base, new, tool, preset = k
            ref = enc or dec
            run = runs.get(ref['run_id'], {})
            cores = parse_cpus(ref['cores'] or '')
            level = int(preset[1:]) if tool == 'ndelta' and preset[1:].isdigit() else None
            rec = {
                'set': sname, 'case': case, 'split': split, 'base': base, 'new': new,
                'base_size': ref['base_bytes'], 'new_size': ref['new_bytes'], 'tool': f'{tool} {preset}',
                'group': tool, 'level': level, 'cores': cores, 'threads_visible': len(cores),
                'utc_start': ref['utc_ts'], 'version': (run.get('ndelta_commit') if tool == 'ndelta' else versions.get(tool)),
                'host': run.get('host'), 'machine': platform.machine(), 'ndelta_commit': run.get('ndelta_commit'),
                'ndelta_sha256': run.get('ndelta_sha256'), 'toolset': 'tools-static',
                'budget': budget, 'cache_state': cache_state, 'exposure_flags': ref['exposure_flags'], 'status': st,
            }
            if st == 'ok':
                e, d = enc['attempts'], dec['attempts']
                rec.update(delta=enc['delta_bytes'], enc=[x['wall_ns'] / 1e9 for x in e], dec=[x['wall_ns'] / 1e9 for x in d],
                           enc_cpu=[cpu_s(x) for x in e], dec_cpu=[cpu_s(x) for x in d],
                           mem_kib=max(x['ru_maxrss_kib'] for x in e + d), dec_mem_kib=max(x['ru_maxrss_kib'] for x in d),
                           verified=True)
            elif st in ('tool_limit', 'policy_skip', 'unsupported'):
                rec.update(delta=None, skipped=reason or st, verified=None)
            else:
                rec.update(delta=None, error=reason or st, verified=False)
            kout.write(json.dumps(rec) + '\n')
            n_kit += 1
    print(f'[EXPORT] wrote {n_raw} raw rows -> {out_path}, {n_kit} kit rows -> {kit_p}, {n_fail} non-ok -> {fail_p}')


LIBMICRO_QUOTAS = [
    ('tier4-stress', 6, ('tiny/', 'edge/')),
    ('fresh-source', 4, ('',)),
    ('fresh-doc', 3, ('',)),
    ('fresh-data', 2, ('',)),
    ('fresh-media-font', 10, ('font/', 'image-png/', 'image-jpg/', 'image-webp/', 'pdf/')),
    ('fresh-zip-family', 5, ('',)),
]


def pick_libmicro_pairs():
    """The frozen 30-pair sample (15 text + 15 binary, 64 B to 1 MiB, one pair per case)."""
    picked = []
    for sname, limit, prefixes in LIBMICRO_QUOTAS:
        seen = set()
        for it in expand_pairs_from_manifest(sname)[0]:
            if len(seen) == limit:
                break
            if it['case_name'] in seen or not it['case_name'].startswith(prefixes):
                continue
            if 64 <= it['base_bytes'] <= 1024 * 1024 and 64 <= it['new_bytes'] <= 1024 * 1024:
                seen.add(it['case_name'])
                picked.append(it)
        if len(seen) != limit:
            raise RuntimeError(f'libmicro sample needs {limit} pairs from {sname}, found {len(seen)}')
    return picked


def run_libmicro_mode(db, run_id, cpu1, house_cpus, cg_mgr, ram_root, no_ac_check=False, skip_assert=False,
                      allow_campaign_change=False):
    """In-process library micro-benchmark on one core, behind the same gates as every other timed phase."""
    os.sched_setaffinity(0, set(house_cpus))
    assert_machine_isolation('ram', house_cpus, [cpu1], skip_assert=skip_assert)
    cal = require_calibration(db, [cpu1], skip_assert)
    cg_mgr.self_check([cpu1])
    launcher = LauncherClient()
    med_ms, max_rss = launcher.self_check([cpu1], cg_mgr)
    record_run_metadata(db, run_id, house_cpus, med_ms, max_rss, notes='libmicro <=1MiB text+binary',
                        f_ccd0=cal.get('f_ccd0_mhz'), f_ccd1=cal.get('f_ccd1_mhz'), require_prereg=not skip_assert,
                        freq_cpu=cpu1, allow_campaign_change=allow_campaign_change)
    pause_event = threading.Event()
    sampler = TelemetrySampler(db, run_id, pause_event, enforce_ac=not no_ac_check)
    sampler.start()
    ram_in = os.path.join(ram_root, 'inputs', 'libmicro')
    os.makedirs(ram_in, exist_ok=True)
    leaf = '-'
    try:
        pairs = pick_libmicro_pairs()
        tsv_p, out_p = os.path.join(ram_in, 'pairs.tsv'), os.path.join(ram_in, 'rows.jsonl')
        with open(tsv_p, 'w') as tf:
            for it in pairs:
                bp = stage_file_to_ram(it['base_path'], ram_in, it['base_sha'])
                np = stage_file_to_ram(it['new_path'], ram_in, it['new_sha'])
                tf.write('\t'.join((f"{it['set_name']}:{it['case_name']}:{it['base_id']}->{it['new_id']}", it['set_name'], bp, np)) + '\n')
        for try_idx in range(2):
            while pause_event.is_set():
                time.sleep(1)
            pauses = sampler.pause_count
            leaf = cg_mgr.create_leaf('libmicro', [cpu1], 4 * (1 << 30))
            r = launcher.run([LIBMICRO_BIN, tsv_p], cpus=[cpu1], cg_path=leaf, stdout=out_p, timeout_ms=600_000)
            cg_st = cg_mgr.read_stats(leaf)
            cg_mgr.remove_leaf(leaf)
            leaf = '-'
            if r['code'] != 0 or r['timed_out']:
                raise RuntimeError(f'libmicro-bin failed: code={r["code"]} timed_out={r["timed_out"]}')
            anom = _check_clock_anomaly(r['eff_mhz'], cal.get('f_ccd0_mhz'))
            if not anom and sampler.pause_count == pauses:
                break
        rows = [json.loads(ln) for ln in open(out_p) if ln.strip()]
        db.record_event(run_id, 'libmicro', {
            'cpu': cpu1, 'pairs': len(pairs), 'eff_mhz': r['eff_mhz'], 'clock_anomaly': bool(anom),
            'ru_maxrss_kib': r['ru_maxrss_kib'], 'pids_peak': cg_st['pids_peak'], 'rows': rows,
        })
        print(f'[LIBMICRO] recorded {len(rows)} rows across {len(pairs)} text+binary pairs on CPU {cpu1} (eff_mhz={r["eff_mhz"]})')
    finally:
        cg_mgr.remove_leaf(leaf)
        launcher.close()
        sampler.stop()
        shutil.rmtree(ram_in, ignore_errors=True)


def load_case_list(path):
    """Load case list from mini-repro-30m.json or plain text file -> dict[set_name, set[case_name]] or set[case_name]."""
    if path.endswith('.json'):
        d = json.load(open(path))
        if 'buckets' in d:
            return {k: set(v) for k, v in d['buckets'].items()}
    return {ln.strip() for ln in open(path) if ln.strip() and not ln.startswith('#')}


DRY_SETS = ('fresh-source', 'fresh-elf-x64', 'fresh-zip-family', 'fresh-pkg-zst', 'fresh-pkg-deb-tar', 'tier4-stress')
DRY_SKIP = {
    'ndelta': ('-0', '-2', '-4', '-6'), 'zstd': ('-9', '-22'), 'brotli': ('-q9', '-q11'),
}


def run_dry_run(ram_dir, use_cgroup=False):
    """Untimed end-to-end pass over every wrapper, both budgets, chains, resume, libmicro, analysis input and export.
    Jobs run several at a time on separate cores: nothing here is a measurement."""
    shutil.rmtree(ram_dir, ignore_errors=True)
    os.makedirs(ram_dir)
    db_p = os.path.join(ram_dir, 'dryrun.sqlite')
    db = BenchDB(db_p)
    cg = CgroupManager(enabled=use_cgroup)
    cg.self_check([0])
    launcher = LauncherClient()
    med_ms, max_rss = launcher.self_check([0], cg)
    launcher.close()
    print(f'[DRY-RUN] launcher self-check PASSED: median={med_ms:.3f} ms, max_rss={max_rss} KiB (cgroup={use_cgroup})', flush=True)
    run_id = 'dry-run-' + time.strftime('%Y%m%dT%H%M%S', time.gmtime())
    record_run_metadata(db, run_id, [0], med_ms, max_rss, notes='untimed dry run')

    ram_in = os.path.join(ram_dir, 'inputs')
    os.makedirs(ram_in)

    def stage(it):
        it['base_path'] = stage_file_to_ram(it['base_path'], ram_in, it['base_sha'])
        it['new_path'] = stage_file_to_ram(it['new_path'], ram_in, it['new_sha'], suffix=('.new' if it['base_sha'] == it['new_sha'] else ''))
        return it

    jobs = []
    for sname in DRY_SETS:
        pitems, news, _ = expand_pairs_from_manifest(sname)
        it = stage(min((x for x in pitems if x['base_bytes'] > 0 and x['new_bytes'] > 0), key=lambda x: x['base_bytes'] + x['new_bytes']))
        for budget in ('1c', '8c'):
            for tool, preset in tm.presets_for_pair(sname, it['case_name'], it['base_path'], it['new_path'], budget, case_meta=it['case_meta']):
                if preset not in DRY_SKIP.get(tool, ()):
                    jobs.append((it, tool, preset, budget))
        ni = next(n for n in news if n['new_sha'] == it['new_sha'])
        sit = dict(ni, base_id='NONE', base_sha=ni['new_sha'], base_bytes=0, new_path=stage_file_to_ram(ni['new_path'], ram_in, ni['new_sha']))
        sit['base_path'] = sit['new_path']
        jobs += [(sit, t, p, '1c') for t, p in tm.standalone_presets_for_set(sname, '1c')]
    jobs += [(it, 'rdiff', 'default', '1c'), (it, 'ndelta', '-3-stream', '1c')]
    t4 = {x['case_name']: x for x in expand_pairs_from_manifest('tier4-stress')[0]}
    for want in ('empty/zero-to-4k', 'edge/ident-1k'):
        it = stage(t4[want])
        jobs += [(it, t, p, '1c') for t, p in tm.presets_for_pair('tier4-stress', want, it['base_path'], it['new_path'], '1c', case_meta=it['case_meta'])
                 if t in ('bsdiff', 'xdelta3', 'ndelta', 'zstd') and p not in DRY_SKIP.get(t, ())]

    ch_m = json.load(open(find_manifest('fresh-text-chains')))
    ch_case = dict(ch_m['cases'][0], versions=ch_m['cases'][0]['versions'][:5])
    digests = registered_digests('fresh-text-chains', ch_m)

    # One-core jobs on CCD0 cores, eight-core jobs one at a time on CCD1.
    q1, q8 = queue.Queue(), queue.Queue()
    for j in jobs:
        (q8 if j[3] == '8c' else q1).put(j)

    def drain(q, cpus):
        lc = LauncherClient()
        try:
            while True:
                try:
                    it, tool, preset, budget = q.get_nowait()
                except queue.Empty:
                    return
                run_pair_tool_job(db, run_id, lc, cg, cpus, it, tool, preset, budget, ram_dir, lambda: 0, fixed_repeats=1)
        finally:
            lc.close()

    def chain_part(cpus, budget):
        lc = LauncherClient()
        try:
            for _ in range(2):  # the second pass must find everything done
                run_chain_case(db, run_id, lc, cg, cpus, 'fresh-text-chains', ch_m['split'], ch_case, digests, budget,
                               ram_dir, lambda: 0, db.chain_resume_state('fresh-text-chains'), fixed_repeats=1)
        finally:
            lc.close()

    ccd1 = [c for c in range(16, 32, 2) if os.path.exists(f'/sys/devices/system/cpu/cpu{c}/cpufreq')]
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(drain, q1, [c]) for c in (2, 4, 6, 8, 10)]
        futs += [ex.submit(drain, q8, ccd1), ex.submit(chain_part, [12], '1c')]
        futs += [ex.submit(run_libmicro_mode, db, run_id + '-libmicro', 14, [0], cg, ram_dir, no_ac_check=True, skip_assert=True)]
        for fu in futs:
            fu.result()
    chain_part(ccd1, '8c')
    print(f'[DRY-RUN] {len(jobs)} pair jobs + chains finished', flush=True)

    res_pages, cst = evict_and_check_mincore([it['base_path']])
    print(f'[DRY-RUN] mincore check returned resident_pages={res_pages} state={cst}', flush=True)

    print('[DRY-RUN] status counts:', db.conn.execute('SELECT status, COUNT(*) FROM job GROUP BY status').fetchall(), flush=True)
    dup = db.conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM job GROUP BY case_name, chain_mode, chain_step, base_ids, new_id, recovery_id, tool, preset, budget, stage, attempt HAVING COUNT(*) > 1)").fetchone()[0]
    bad = db.conn.execute("SELECT set_name, case_name, tool, preset, budget, stage, status, reason FROM job WHERE status IN ('wrong_output', 'error')").fetchall()
    for b in bad:
        print('  [BAD]', b, flush=True)
    export_jsonl(db_p, os.path.join(ram_dir, 'dryrun.jsonl'))
    db.close()
    if bad or dup:
        print(f'[DRY-RUN] FAILED: {len(bad)} bad rows, {dup} duplicated attempts', flush=True)
        sys.exit(1)
    print('[DRY-RUN] ALL CHECKS PASSED!', flush=True)


def require_calibration(db, ccd0_cpus, skip_assert, any_ccd0=False, ccd1_cpus=None):
    """Return the newest usable calib_start for the current clock, or refuse to run timed jobs without one."""
    cpu = ccd0_cpus[0] if ccd0_cpus else 0
    cal = db.latest_calib_start(fixed_mhz=read_actual_fixed_mhz(cpu), ccd0_cpus=None if any_ccd0 else ccd0_cpus)
    if cal is None:
        if skip_assert:
            return {}
        raise RuntimeError(f'No calibration in this database for {read_actual_fixed_mhz(cpu)} MHz on CPUs {ccd0_cpus}: run calibrate.py --mode start first')
    if not skip_assert:
        if not cal.get('soak_ok'):
            raise RuntimeError('The newest calibration for this clock did not pass its heat soak: run calibrate.py --mode start again')
        if not any_ccd0 and ccd0_cpus[:1] != list(cal.get('ccd0_cpus') or ())[:1]:
            raise RuntimeError(f'Calibration measured CPU {(cal.get("ccd0_cpus") or [None])[0]} as the 1-core CPU, not {ccd0_cpus[0]}')
        if ccd1_cpus and list(ccd1_cpus) != list(cal.get('ccd1_cpus') or ()):
            raise RuntimeError(f'Calibration covered 8-core CPUs {cal.get("ccd1_cpus")}, not {ccd1_cpus}')
    return cal


def filter_chain_cases(set_name, m, case_filter=None, split=None, allow_missing=False):
    """Chain cases of a manifest that are wanted and complete on disk -> (cases, missing case names)."""
    croot, gone = corpus_root_for_set(set_name), unfetchable_cases(set_name)
    cases, missing = [], []
    for c in m['cases']:
        if (case_filter is not None and c['case'] not in case_filter) or (split and c.get('split', m['split']) != split):
            continue
        if c['case'] in gone:
            continue
        if all(os.path.exists(os.path.join(croot, c['case'], vn)) for vn, _ in c['versions']):
            cases.append(c)
        else:
            missing.append(c['case'])
    if missing and not allow_missing:
        raise FileNotFoundError(f'Set {set_name} is missing {len(missing)} chain cases on disk (first 5: {missing[:5]}). '
                                'Run kit/fetch.py or pass --allow-missing-tier1.')
    return cases, missing


def run_benchmark_sets(args):
    house_cpus = parse_cpus(args.house)
    ccd0_cpus = parse_cpus(args.ccd0)
    ccd1_cpus = parse_cpus(args.ccd1) if args.ccd1 else []
    skip = args.skip_machine_assert
    is_disk_mode = (args.mode == 'disk')
    os.sched_setaffinity(0, set(house_cpus))
    assert_machine_isolation('disk' if is_disk_mode else 'ram', house_cpus, ccd0_cpus, ccd1_cpus, skip_assert=skip)

    db = BenchDB(args.db)
    cal = require_calibration(db, ccd0_cpus, skip, any_ccd0=is_disk_mode, ccd1_cpus=ccd1_cpus)

    phase_m_overlap = args.phase_m_overlap
    if phase_m_overlap and not skip and not cal.get('allow_phase_m_overlap'):
        print('[GATE] Phase M overlap requested, but calibration (d) or the heat soak did not pass -> disabling overlap!', flush=True)
        phase_m_overlap = False
    ccd1_1c = args.ccd1_1c and bool(ccd1_cpus) and not is_disk_mode
    if ccd1_1c and not skip and not cal.get('allow_ccd1_1c'):
        print('[GATE] A second 1-core worker on CCD1 was requested, but calibration (e) or (f) did not pass -> one worker only', flush=True)
        ccd1_1c = False
    if not skip and not is_disk_mode:
        rec_w = int(cal['c_recommended_workers'])
        if rec_w < len(ccd0_cpus):
            print(f'[GATE] One 1-core job at a time per CCD: CCD0 workers {len(ccd0_cpus)} -> {rec_w}', flush=True)
            ccd0_cpus = ccd0_cpus[:rec_w]

    cg = CgroupManager(enabled=(not args.no_cgroup))
    cg.self_check(ccd0_cpus[:1])
    if ccd1_cpus:
        cg.self_check(ccd1_cpus)
    sc_launcher = LauncherClient()
    med_ms, max_rss = sc_launcher.self_check(ccd0_cpus[:1], cg)
    sc_launcher.close()
    print(f'[GATE] Launcher self-check PASSED: median={med_ms:.3f} ms (<1.5ms), max_rss={max_rss} KiB (<2048KiB)', flush=True)

    run_id = args.run_id or ('run-' + time.strftime('%Y%m%dT%H%M%S', time.gmtime()))
    f_ccd0, f_ccd1 = cal.get('f_ccd0_mhz'), cal.get('f_ccd1_mhz')
    record_run_metadata(db, run_id, house_cpus, med_ms, max_rss, notes=args.notes or args.mode,
                        f_ccd0=f_ccd0, f_ccd1=f_ccd1, require_prereg=not (skip or args.allow_dirty),
                        freq_cpu=ccd0_cpus[0], allow_campaign_change=args.allow_campaign_change)

    pause_event = threading.Event()
    sampler = TelemetrySampler(db, run_id, pause_event, enforce_ac=(not args.no_ac_check))
    sampler.start()

    ram_root = args.ram_dir
    os.makedirs(os.path.join(ram_root, 'inputs'), exist_ok=True)
    os.makedirs(os.path.join(ram_root, 'work'), exist_ok=True)

    case_map = load_case_list(args.case_list) if args.case_list else None
    only_jobs = {}
    if args.job_list:
        listed = json.load(open(args.job_list))
        only_jobs = {s: {tuple(k) for k in keys} for s, keys in listed['jobs'].items()}
        case_map = {**{s: {k[0] for k in keys} for s, keys in only_jobs.items()}, **{s: set(c) for s, c in listed['chain_cases'].items()}}
        sets = list(case_map)
    elif args.sets:
        sets = [s.strip() for s in args.sets.split(',') if s.strip()]
    elif isinstance(case_map, dict):
        sets = list(case_map.keys())
    else:
        raise ValueError('Must pass --sets or --case-list (mini-repro-30m.json)')

    active_lock = threading.Lock()
    active_workers = [0]

    def get_corunners():
        with active_lock:
            return max(0, active_workers[0] - 1)

    def pool_worker(cpus, q, run_one):
        """Drain one queue on one core group, counting itself among the active co-runners."""
        lc = LauncherClient()
        try:
            while True:
                while pause_event.is_set():
                    time.sleep(1)
                try:
                    item = q.get_nowait()
                except queue.Empty:
                    return
                with active_lock:
                    active_workers[0] += 1
                try:
                    run_one(lc, cpus, item)
                finally:
                    with active_lock:
                        active_workers[0] -= 1
        finally:
            lc.close()

    def run_pools(items_1c, items_8c, run_one, serial):
        """8-core queue on CCD1, 1-core queue on CCD0 and, once CCD1 is free, one 1-core worker there too. Each kind of
        overlap happens only if its own calibration gate passed; the disk tier is strictly one job at a time."""
        q1_q, q8_q = queue.Queue(), queue.Queue()
        for x in items_1c: q1_q.put(x)
        for x in items_8c: q8_q.put(x)
        overlap = phase_m_overlap and not serial and ccd1_cpus

        def ccd1_side():
            if overlap and not q8_q.empty():
                pool_worker(ccd1_cpus, q8_q, run_one)
            if ccd1_1c and not serial:
                pool_worker(ccd1_cpus[:1], q1_q, run_one)

        if ccd1_cpus and not q8_q.empty() and not overlap:
            pool_worker(ccd1_cpus, q8_q, run_one)
        w1 = ccd0_cpus[:1] if serial else ccd0_cpus
        with cf.ThreadPoolExecutor(max_workers=len(w1) + 1) as ex:
            futs = [ex.submit(ccd1_side)] + [ex.submit(pool_worker, [c], q1_q, run_one) for c in w1]
            for fu in futs:
                fu.result()

    clock_for = lambda cpus: f_ccd1 if cpus[0] in ccd1_cpus else f_ccd0

    try:
        for sname in sets:
            storage = 'disk' if sname == 'tier3-disk' else 'ram'
            if (storage == 'disk') != is_disk_mode:
                raise RuntimeError(f'{sname} is a {storage} set but --mode is {args.mode}')
            assert_machine_isolation(storage, house_cpus, ccd0_cpus, ccd1_cpus, skip_assert=skip)
            db.record_event(run_id, 'set_start', {'set': sname, 'storage': storage, 'split_filter': args.split})
            m = json.load(open(find_manifest(sname)))
            cfilter = case_map.get(sname) if isinstance(case_map, dict) else case_map
            rng = random.Random(SEED)

            if m['layout'] == 'chains':
                cases, missing_cases = filter_chain_cases(sname, m, cfilter, args.split, args.allow_missing_tier1)
                if missing_cases:
                    db.record_event(run_id, 'missing_cases', {'set': sname, 'count': len(missing_cases), 'cases': missing_cases})
                rng.shuffle(cases)
                digests, resume = registered_digests(sname, m), db.chain_resume_state(sname)

                def run_chain(lc, cpus, item):
                    c, budget = item
                    run_chain_case(db, run_id, lc, cg, cpus, sname, m['split'], c, digests, budget, ram_root, get_corunners,
                                   resume, is_bin_chain=(sname == 'fresh-bin-chains'), pause_event=pause_event, target_mhz=clock_for(cpus))

                run_pools([(c, '1c') for c in cases], [(c, '8c') for c in cases] if ccd1_cpus else [], run_chain, serial=False)
            else:
                pair_items, unique_news, missing_cases = expand_pairs_from_manifest(
                    sname, storage=storage, case_filter=cfilter, split_filter=args.split, allow_missing=args.allow_missing_tier1)
                if missing_cases:
                    db.record_event(run_id, 'missing_cases', {'set': sname, 'count': len(missing_cases), 'cases': missing_cases})
                stage_pair_inputs(sname, storage, pair_items, unique_news, ram_root)
                q1, q8 = build_pair_queues(db, sname, storage, pair_items, unique_news, with_8c=bool(ccd1_cpus), only=only_jobs.get(sname))
                rng.shuffle(q1)
                rng.shuffle(q8)
                print(f'[SET] {sname} ({storage}): queued {len(q1)} 1c jobs + {len(q8)} 8c jobs', flush=True)

                def run_pair(lc, cpus, item):
                    it, tool, preset, budget, rrec = item
                    run_pair_tool_job(db, run_id, lc, cg, cpus, it, tool, preset, budget, ram_root, get_corunners,
                                      resume_rec=rrec, target_mhz=clock_for(cpus), pause_event=pause_event)

                run_pools(q1, q8, run_pair, serial=(storage == 'disk'))
            if storage == 'ram':
                shutil.rmtree(os.path.join(ram_root, 'inputs', sname), ignore_errors=True)
            db.record_event(run_id, 'set_done', {'set': sname})
    finally:
        sampler.stop()
        db.close()


def stage_pair_inputs(sname, storage, pair_items, unique_news, ram_root):
    """Copy a set into the RAM disk, or for the disk tier check the files in place; every file is hash-checked."""
    if storage == 'disk':
        want = {}
        for it in pair_items:
            want[it['base_path']], want[it['new_path']] = it['base_sha'], it['new_sha']
        for p, sha in want.items():
            if sha256_file(p) != sha:
                raise RuntimeError(f'Tier 3 disk SHA-256 mismatch on {p}')
        return
    ram_in = os.path.join(ram_root, 'inputs', sname)
    os.makedirs(ram_in, exist_ok=True)
    srcs = {p for it in pair_items for p in (it.get('base_paths') or [it['base_path']]) + [it['new_path']]}
    need = sum(os.path.getsize(p) for p in srcs)
    held = MEM.acquire(need, need, ram_root)
    try:
        for it in pair_items:
            if it.get('base_paths'):
                it['base_paths'] = [stage_file_to_ram(p, ram_in, s) for p, s in zip(it['base_paths'], it['base_shas'])]
                it['base_path'] = it['base_paths'][-1]
            else:
                it['base_path'] = stage_file_to_ram(it['base_path'], ram_in, it['base_sha'])
            it['new_path'] = stage_file_to_ram(it['new_path'], ram_in, it['new_sha'], suffix=('.new' if it['base_sha'] == it['new_sha'] else ''))
        for it in unique_news:
            it['new_path'] = stage_file_to_ram(it['new_path'], ram_in, it['new_sha'])
    finally:
        MEM.release(held, need)


def pair_job_done(rec):
    if not rec:
        return False
    if rec['enc_term'] or rec['dec_term']:
        return True
    return (rec['enc_req'] is not None and len(rec['enc_ok']) >= rec['enc_req']
            and rec['dec_req'] is not None and len(rec['dec_ok']) >= rec['dec_req'])


def build_pair_queues(db, sname, storage, pair_items, unique_news, with_8c, only=None):
    """Every scheduled (item, tool, preset, budget, resume record) that is not finished yet -> (1c list, 8c list).
    With `only`, a set of (case, base, new, tool, preset, budget), nothing else is queued and each of them must exist."""
    resume = db.pair_resume_state(sname)
    queues, seen = {'1c': [], '8c': []}, set()
    for budget in ('1c', '8c') if with_8c else ('1c',):
        todo = [(it, tp) for it in pair_items
                for tp in tm.presets_for_pair(sname, it['case_name'], it['base_path'], it['new_path'], budget, storage=storage, case_meta=it.get('case_meta'))]
        for ni in unique_news:
            sit = dict(ni, base_id='NONE', base_path=ni['new_path'], base_sha=ni['new_sha'], base_bytes=0)
            todo += [(sit, tp) for tp in tm.standalone_presets_for_set(sname, budget, storage=storage)]
        for it, (tool, preset) in todo:
            key = (it['case_name'], it['base_id'], it['new_id'], tool, preset, budget)
            if only is not None and key not in only:
                continue
            seen.add(key)
            rec = resume.get(key)
            if not pair_job_done(rec):
                queues[budget].append((it, tool, preset, budget, rec))
    if only is not None and only - seen:
        raise RuntimeError(f'{sname}: {len(only - seen)} listed jobs are not in the schedule, first: {min(only - seen)}')
    return queues['1c'], queues['8c']


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', required=True, choices=['dry-run', 'snapshot', 'run', 'disk', 'libmicro', 'export-jsonl'])
    ap.add_argument('--db', default=os.path.join(FB, 'results', 'bench.sqlite'))
    ap.add_argument('--out', default='')
    ap.add_argument('--ram-dir', default='/mnt/fb-ram')
    ap.add_argument('--sets', default='')
    ap.add_argument('--case-list', default='')
    ap.add_argument('--job-list', default='', help='run only the jobs and chains of this file (written by retime.py)')
    ap.add_argument('--split', default=None, choices=['fresh', 'heldout', 'tuning'])
    ap.add_argument('--house', default='0,2')
    ap.add_argument('--ccd0', default='4,6,8,10,12,14')
    ap.add_argument('--ccd1', default='16,18,20,22,24,26,28,30')
    ap.add_argument('--cpu1', type=int, default=None, help='single 1-core CPU (default 2 for disk, 4 for libmicro)')
    ap.add_argument('--run-id', default='')
    ap.add_argument('--notes', default='')
    ap.add_argument('--phase-m-overlap', action='store_true')
    ap.add_argument('--ccd1-1c', action='store_true', help='also run one 1-core job on CCD1 while no 8-core job is there (needs calibration (e) and (f))')
    ap.add_argument('--use-cgroup', action='store_true')
    ap.add_argument('--no-cgroup', action='store_true')
    ap.add_argument('--no-ac-check', action='store_true')
    ap.add_argument('--skip-machine-assert', action='store_true')
    ap.add_argument('--allow-dirty', action='store_true', help='accept uncommitted code or manifests (never for published runs)')
    ap.add_argument('--allow-campaign-change', action='store_true', help='log and accept a changed tool build or revision in this database')
    ap.add_argument('--allow-missing-tier1', action='store_true')
    args = ap.parse_args()

    if args.mode == 'snapshot':
        snapshot_machine(args.out or os.path.join(FB, 'results', 'machine-snapshot.txt'))
    elif args.mode == 'dry-run':
        run_dry_run(args.ram_dir if args.ram_dir != '/mnt/fb-ram' else '/tmp/fb-dryrun', use_cgroup=args.use_cgroup)
    elif args.mode == 'export-jsonl':
        export_jsonl(args.db, args.out or os.path.join(FB, 'results', 'export.jsonl'))
    elif args.mode == 'libmicro':
        db = BenchDB(args.db)
        try:
            run_libmicro_mode(db, args.run_id or ('libmicro-' + time.strftime('%Y%m%dT%H%M%S', time.gmtime())),
                              args.cpu1 if args.cpu1 is not None else 4, parse_cpus(args.house),
                              CgroupManager(enabled=(not args.no_cgroup)), args.ram_dir, no_ac_check=args.no_ac_check,
                              skip_assert=args.skip_machine_assert, allow_campaign_change=args.allow_campaign_change)
        finally:
            db.close()
    else:
        if args.job_list and (args.mode == 'disk' or args.sets or args.case_list):
            ap.error('--job-list goes with --mode run and replaces --sets and --case-list')
        if args.mode == 'disk':
            args.sets, args.house = 'tier3-disk', '0'
            args.ccd0 = str(args.cpu1 if args.cpu1 is not None else 2)
        run_benchmark_sets(args)


if __name__ == '__main__':
    main()
