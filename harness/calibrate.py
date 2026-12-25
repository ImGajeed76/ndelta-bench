#!/usr/bin/env python3
"""calibrate.py — heat soak, calibration (a)-(f), end-of-run drift check,
8c-to-1c recompress cross-check, and the final Turbo+SMT spot-check.
"""
import argparse, collections, json, os, random, shutil, statistics, subprocess, sys, tempfile, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_bench as rb
import toolmatrix as tm

CALIB_SETS = ('fresh-source', 'fresh-elf-x64', 'fresh-zip-family', 'fresh-pkg-zst')
SUITE_TOOLS = [('ndelta', '-1'), ('ndelta', '-3'), ('hdiffz', 'fast'), ('hdiffz', 'max'), ('zstd', '-3'), ('zstd', '-19')]
SUITE_TOOLS_1C = [('xdelta3', 'def'), ('bsdiff', 'default'), ('brotli', '-q11')]
LARGE_TOOLS = [('ndelta', '-1'), ('ndelta', '-3'), ('hdiffz', 'fast'), ('zstd', '-3'), ('zstd', '-19')]
LOAD_MIX = [('ndelta', '-3'), ('hdiffz', 'max'), ('zstd', '-19')]
JOB_TIMEOUT_MS = 300_000
MEM_MAX = 16 * 1024**3
MIB = 1 << 20


def stage_item(it, ram_in):
    os.makedirs(ram_in, exist_ok=True)
    same = '.new' if it['base_sha'] == it['new_sha'] else ''
    return dict(it, base_path=rb.stage_file_to_ram(it['base_path'], ram_in, it['base_sha']),
                new_path=rb.stage_file_to_ram(it['new_path'], ram_in, it['new_sha'], suffix=same))


def pick_calibration_sample(ram_dir):
    """Fixed sample: one ordinary pair per format, plus one large ELF pair that no longer fits the L3 cache."""
    ram_in = os.path.join(ram_dir, 'inputs', 'calib')
    picks = []
    for sname in CALIB_SETS:
        items = rb.expand_pairs_from_manifest(sname)[0]
        it = next(x for x in items if 8_000 <= x['new_bytes'] <= 25 * MIB)
        picks.append(dict(stage_item(it, ram_in), key=f'{sname}/medium'))
        if sname == 'fresh-elf-x64':
            big = min((x for x in items if 25 * MIB < x['new_bytes'] <= 80 * MIB), key=lambda x: (x['new_bytes'], x['case_name']))
            picks.append(dict(stage_item(big, ram_in), key=f'{sname}/large'))
    return picks


def encode_once(launcher, cg, cpus, it, tool, preset, budget, wd, tag):
    dp = os.path.join(wd, f'{tag}.delta')
    try:
        return rb.execute_tool_attempt(launcher, cg, cpus, MEM_MAX, tool, preset, 'encode', budget, it['base_path'], it['new_path'],
                                       dp, '-', it['base_bytes'], it['new_bytes'], wd, 'ram', JOB_TIMEOUT_MS)
    finally:
        if os.path.exists(dp):
            os.remove(dp)


def run_calib_suite(launcher, cg, cpus, sample, budget, ram_dir, only=None, wait_unpaused=lambda: None):
    """Median encode time of every (sample pair, tool) as key -> {med_ns, eff_mhz}; 15 runs under
    200 ms (one odd run of a 5 ms job must not decide a gate), 3 under 10 s, otherwise one.
    A failed job raises: a calibration with holes in it must not pass."""
    core_b = tm.normalize_budget(budget)
    out = {}
    with tempfile.TemporaryDirectory(dir=ram_dir) as wd:
        for it in sample:
            tools = (LARGE_TOOLS if it['key'].endswith('/large') else SUITE_TOOLS) + (SUITE_TOOLS_1C if core_b == '1c' and not it['key'].endswith('/large') else [])
            for tool, preset in tools:
                key = f'{it["key"]}:{tool}:{preset}'
                if (only is not None and key not in only) or tm.check_preflight_limit(tool, preset, it['base_bytes'], it['new_bytes'])[0]:
                    continue
                walls, mhzs, repeats = [], [], 1
                while len(walls) < repeats:
                    wait_unpaused()
                    r = encode_once(launcher, cg, cpus, it, tool, preset, budget, wd, 'suite')
                    if r['status'] != 'ok':
                        raise RuntimeError(f'Calibration job {key} ({budget}) failed: {r["status"]} {r["reason"]}')
                    walls.append(r['wall_ns'])
                    mhzs += [r['eff_mhz']] if r['eff_mhz'] else []
                    if len(walls) == 1:
                        repeats = 15 if walls[0] < 200e6 else 3 if walls[0] < 10e9 else 1
                out[key] = {'med_ns': int(statistics.median(walls)), 'eff_mhz': round(statistics.median(mhzs), 2) if mhzs else None}
    return out


def evaluate_interference_gate(base_map, test_map, load_problems=()):
    """Gate: per-tool and per-bucket median slowdown <= 3%, worst <= 5%, spread between tools <= 3%.
    A gap in the results, or background load that did not really run, fails it."""
    if load_problems:
        return {'pass': False, 'reason': 'background_load_unhealthy', 'load_problems': list(load_problems), 'per_key': {}}
    if not base_map:
        return {'pass': False, 'reason': 'empty_baseline', 'per_key': {}}
    missing = [k for k in base_map if k not in test_map or base_map[k]['med_ns'] <= 0]
    if missing:
        return {'pass': False, 'reason': f'missing_keys:{len(missing)}', 'missing': missing, 'per_key': {}}
    per_key, by_tool, by_bucket = {}, collections.defaultdict(list), collections.defaultdict(list)
    for k, bv in base_map.items():
        bucket, tool = k.split(':', 1)
        per_key[k] = test_map[k]['med_ns'] / bv['med_ns']
        by_tool[tool].append(per_key[k])
        by_bucket[bucket].append(per_key[k])
    tool_meds = {t: statistics.median(v) for t, v in by_tool.items()}
    bucket_meds = {b: statistics.median(v) for b, v in by_bucket.items()}
    worst, spread = max(per_key.values()), max(tool_meds.values()) - min(tool_meds.values())
    rnd = lambda d: {k: round(v, 4) for k, v in d.items()}
    return {
        'pass': max(tool_meds.values()) <= 1.03 and max(bucket_meds.values()) <= 1.03 and worst <= 1.05 and spread <= 0.03,
        'median_ratio': round(statistics.median(per_key.values()), 4), 'max_ratio': round(worst, 4),
        'min_ratio': round(min(per_key.values()), 4), 'tool_spread': round(spread, 4),
        'tool_medians': rnd(tool_meds), 'bucket_medians': rnd(bucket_meds), 'per_key': rnd(per_key),
    }


def evaluate_drift_unrounded(a_map, b_map):
    """Exact integer two-sided drift check: 100 * abs(b - a) > 2 * a."""
    missing = sorted(set(a_map) ^ set(b_map))
    flagged, ratios = {}, {}
    for k in sorted(set(a_map) & set(b_map)):
        a_ns, b_ns = int(a_map[k]['med_ns']), int(b_map[k]['med_ns'])
        ratios[k] = round(b_ns / a_ns, 5) if a_ns > 0 else None
        if a_ns <= 0 or 100 * abs(b_ns - a_ns) > 2 * a_ns:
            flagged[k] = {'a_ns': a_ns, 'b_ns': b_ns, 'ratio': ratios[k]}
    return {'missing': missing, 'flagged_gt_2pct': flagged, 'passed': bool(a_map) and not missing and not flagged, 'ratios': ratios}


class BackgroundLoad:
    """Mixed heavy load on fixed core groups for the length of a `with` block. After it, `problems` names every
    worker that crashed, had a failed job, or never finished one, and `mhz` holds (time, eff_mhz) per group."""
    def __init__(self, groups, sample, cg, ram_dir, pause_event=None):
        self.pause_event = pause_event or threading.Event()
        self.sample, self.cg, self.ram_dir = sample, cg, ram_dir
        self.stop_ev = threading.Event()
        self.mhz = [[] for _ in groups]
        self.errors = [[] for _ in groups]
        self.groups = groups
        self.problems = []
        self.threads = [threading.Thread(target=self._work, args=(i,), daemon=True) for i in range(len(groups))]

    def _work(self, i):
        cpus, budget = self.groups[i]
        lc = None
        try:
            lc = rb.LauncherClient()
            with tempfile.TemporaryDirectory(dir=self.ram_dir) as wd:
                n = i  # workers start at different points of the mix
                while not self.stop_ev.is_set():
                    if self.pause_event.is_set():
                        self.stop_ev.wait(1)
                        continue
                    it, (tool, preset) = self.sample[n % len(self.sample)], LOAD_MIX[n % len(LOAD_MIX)]
                    n += 1
                    r = encode_once(lc, self.cg, cpus, it, tool, preset, budget, wd, 'load')
                    if r['status'] != 'ok':
                        self.errors[i].append(f'{it["key"]}:{tool}:{preset}:{r["status"]}:{r["reason"]}')
                    elif r['eff_mhz']:
                        self.mhz[i].append((time.monotonic(), r['eff_mhz']))
        except Exception as e:
            self.errors[i].append(f'worker crashed: {type(e).__name__}: {e}')
        finally:
            if lc:
                lc.close()

    def __enter__(self):
        for th in self.threads:
            th.start()
        time.sleep(2.0)
        return self

    def __exit__(self, *exc):
        self.stop_ev.set()
        for th in self.threads:
            th.join(timeout=JOB_TIMEOUT_MS / 1000 + 30)
        if any(th.is_alive() for th in self.threads):
            raise RuntimeError('A background load worker did not stop: later measurements would run under load')
        for (cpus, _), mhz, errs in zip(self.groups, self.mhz, self.errors):
            if errs:
                self.problems.append(f'cpus {cpus}: {len(errs)} failed, first: {errs[0]}')
            elif not mhz:
                self.problems.append(f'cpus {cpus}: no finished job with a readable clock')
        return False


def clock_stats(log):
    """Early and late median clock of a soak; needs at least four samples to say anything about droop."""
    log = sorted(log)
    if len(log) < 4:
        return {'steady_mhz': None, 'droop_mhz': None, 'samples': len(log)}
    q = max(1, len(log) // 4)
    early, late = statistics.median(x[1] for x in log[:q]), statistics.median(x[1] for x in log[-q:])
    return {'early_mhz': round(early, 2), 'steady_mhz': round(late, 2), 'droop_mhz': round(early - late, 2), 'samples': len(log)}


def judge_soak(s0, s1, problems):
    """Pass only with healthy load, clock samples from both CCDs, and at most 15 MHz droop on each."""
    reasons = list(problems)
    for name, s in (('ccd0', s0), ('ccd1', s1)):
        if s['droop_mhz'] is None:
            reasons.append(f'{name}: only {s["samples"]} clock samples')
        elif s['droop_mhz'] > 15.0:
            reasons.append(f'{name}: clock drooped {s["droop_mhz"]} MHz')
    gap = abs(s0['steady_mhz'] / s1['steady_mhz'] - 1.0) if s0['steady_mhz'] and s1['steady_mhz'] else None
    return {'ccd0': s0, 'ccd1': s1, 'ok': not reasons, 'reasons': reasons, 'ccd_clock_gap': round(gap, 5) if gap is not None else None}


def run_heat_soak(ccd0, ccd1, sample, cg, ram_dir, minutes, pause_event=None):
    print(f'[SOAK] {minutes:.1f} min of mixed load on CCD0={ccd0} CCD1={ccd1}', flush=True)
    t0 = time.monotonic()
    with BackgroundLoad([([c], '1c') for c in ccd0] + [(ccd1, '8c')], sample, cg, ram_dir, pause_event) as bg:
        while (left := minutes * 60.0 - (time.monotonic() - t0)) > 0:
            time.sleep(min(60.0, left))
            print(f'  [SOAK] {(time.monotonic() - t0) / 60:.1f}/{minutes:.1f} min, {sum(map(len, bg.mhz))} jobs, {sum(map(len, bg.errors))} errors', flush=True)
    res = judge_soak(clock_stats([x for m in bg.mhz[:-1] for x in m]), clock_stats(bg.mhz[-1]), bg.problems)
    print(f'[SOAK] {"passed" if res["ok"] else "FAILED"}: {json.dumps(res)}', flush=True)
    return res


def make_mt_xz_fixture(it, wd):
    """Rebuild a real .tar.xz pair the way `xz -T2 -6` writes it, so the stored recipe has to replay two workers."""
    out = dict(it, case_name='fixture-xz-T2/' + it['case_name'])
    for side in ('base', 'new'):
        p = os.path.join(wd, f'fixture.{side}.tar.xz')
        with open(p, 'wb') as f:
            dec = subprocess.Popen([tm.XZ, '-dc', it[f'{side}_path']], stdout=subprocess.PIPE)
            subprocess.run([tm.XZ, '-T2', '-6', '-c'], stdin=dec.stdout, stdout=f, check=True)
            dec.stdout.close()
            if dec.wait() != 0:
                raise RuntimeError(f'xz -dc failed on {it[f"{side}_path"]}')
        out.update({f'{side}_path': p, f'{side}_sha': rb.sha256_file(p), f'{side}_bytes': os.path.getsize(p)})
    return out


def run_recompress_8c_to_1c_check(db, run_id, cg, ccd0, ccd1, ram_dir, wait_unpaused=lambda: None):
    """A recompress patch made with the 8-core budget must decode bit-exact on one core for zstd, gzip and
    multi-threaded xz. Results are recorded before any failure is raised."""
    ram_in = os.path.join(ram_dir, 'inputs', 'crosscheck')
    dt = rb.expand_pairs_from_manifest('fresh-pkg-deb-tar')[0]
    first = lambda items, prefix: stage_item(next(x for x in items if x['case_name'].startswith(prefix)), ram_in)
    results = []
    lc = rb.LauncherClient()
    try:
        with tempfile.TemporaryDirectory(dir=ram_dir) as wd:
            targets = [('zstd', first(rb.expand_pairs_from_manifest('fresh-pkg-zst')[0], 'pkg-zst/')),
                       ('gzip', first(dt, 'tar-gz/gnu-auctex')),  # gzip -9 recreates this one; not every .tar.gz has a recipe
                       ('xz-mt', make_mt_xz_fixture(first(dt, 'tar-xz-mt/libadwaita'), wd))]
            for fmt, it in targets:
                dp, op = os.path.join(wd, 'rc.delta'), os.path.join(wd, 'rc.out')
                run = lambda cpus, stage, budget, out: rb.execute_tool_attempt(
                    lc, cg, cpus, MEM_MAX, 'recompress', 'v2', stage, budget, it['base_path'], it['new_path'], dp, out,
                    it['base_bytes'], it['new_bytes'], wd, 'ram', JOB_TIMEOUT_MS)
                wait_unpaused()
                enc = run(ccd1, 'encode', '8c', '-')
                res = {'format': fmt, 'case': it['case_name'], 'enc_status': enc['status'], 'enc_reason': enc['reason'], 'ok': False}
                if enc['status'] == 'ok':
                    wait_unpaused()
                    dec = run(ccd0[:1], 'decode', '1c', op)
                    same = dec['status'] == 'ok' and os.path.exists(op) and rb.sha256_file(op) == it['new_sha']
                    two = '"-T2"' in dec['argv_json']
                    res.update(dec_status=dec['status'], dec_reason=dec['reason'], bit_exact=same, dec_pids_peak=dec['pids_peak'],
                               ok=same and (fmt != 'xz-mt' or two), **({'recipe_uses_T2': two} if fmt == 'xz-mt' else {}))
                results.append(res)
                for p in (dp, op):
                    if os.path.exists(p):
                        os.remove(p)
    finally:
        lc.close()
        db.record_event(run_id, 'recompress_crosscheck', results)
    print('[CROSSCHECK 8c->1c recompress]', json.dumps(results, indent=2), flush=True)
    if len(results) != 3 or not all(r['ok'] for r in results):
        raise RuntimeError(f'8c->1c recompress cross-check failed: {results}')
    return results


def pick_turbo_pairs(sname):
    """The registered Turbo pairs of a set; analyze.py expects exactly these."""
    import analyze as an
    want = an.turbo_sample(an.load_manifest_index(sname))
    items = {(x['case_name'], x['base_id'], x['new_id']): x for x in rb.expand_pairs_from_manifest(sname)[0]}
    return [items[pk] for pk in want]


def assert_turbo_machine(cpus):
    read = lambda p: open('/sys/devices/system/cpu/' + p).read().strip()
    smt, boost = read('smt/control'), read('cpufreq/boost')
    if smt != 'on' or boost != '1':
        raise RuntimeError(f'Turbo spot-check needs smt=on and boost=1, got smt={smt!r} boost={boost!r}')
    capped = {c: int(read(f'cpu{c}/cpufreq/scaling_max_freq')) // 1000 for c in cpus}
    capped = {c: mhz for c, mhz in capped.items() if mhz < 5000}
    if capped:
        raise RuntimeError(f'Turbo spot-check needs the 3.0 GHz cap lifted, but these CPUs are still limited (MHz): {capped}')


def run_turbo(ctx):
    lc = rb.LauncherClient()
    ram_in = os.path.join(ctx.ram_dir, 'inputs', 'turbo')
    failed = []
    try:
        for sname in tm.TURBO_SETS:
            for it in pick_turbo_pairs(sname):
                it = stage_item(it, ram_in)
                for budget, cpus in (('1c-turbo', ctx.ccd0[:1]), ('8c-turbo', ctx.ccd1)):
                    resume = ctx.db.pair_resume_state(sname)
                    for tool, preset in tm.TURBO_TOOLS:
                        rec = resume.get((it['case_name'], it['base_id'], it['new_id'], tool, preset, budget))
                        if not rb.pair_job_done(rec):
                            rb.run_pair_tool_job(ctx.db, ctx.run_id, lc, ctx.cg, cpus, it, tool, preset, budget, ctx.ram_dir, lambda: 0,
                                                 fixed_repeats=3, resume_rec=rec, pause_event=ctx.pause_event)
                failed += ctx.db.conn.execute("SELECT case_name, tool, preset, budget, status FROM job WHERE set_name=? AND budget LIKE '%turbo' AND status != 'ok'", (sname,)).fetchall()
    finally:
        lc.close()
        shutil.rmtree(ram_in, ignore_errors=True)
    ctx.db.record_event(ctx.run_id, 'turbo_spotcheck_done', {'sets': tm.TURBO_SETS, 'failed': failed})
    if failed:
        raise RuntimeError(f'Turbo spot-check had failures: {failed[:5]}')


class PowerChanged(RuntimeError):
    pass


class Ctx:
    """Shared state of one calibration process. `guard()` rejects results measured across a power or profile change."""
    def __init__(self, args):
        self.args, self.ram_dir = args, args.ram_dir
        self.house, self.ccd0, self.ccd1 = (rb.parse_cpus(x) for x in (args.house, args.ccd0, args.ccd1))
        self.db = rb.BenchDB(args.db)
        self.run_id = f'calib-{args.mode}-' + time.strftime('%Y%m%dT%H%M%S', time.gmtime())
        self.cg = rb.CgroupManager(enabled=not args.no_cgroup)
        self.pause_event = threading.Event()
        self.sampler = rb.TelemetrySampler(self.db, self.run_id, self.pause_event, enforce_ac=not args.no_ac_check)

    def wait_unpaused(self):
        while self.pause_event.is_set():
            time.sleep(1)

    def suite(self, lc, cpus, sample, budget, only=None):
        return run_calib_suite(lc, self.cg, cpus, sample, budget, self.ram_dir, only=only, wait_unpaused=self.wait_unpaused)

    def guard(self, pauses_before):
        if self.sampler.pause_count != pauses_before:
            self.db.record_event(self.run_id, 'calib_invalid', {'reason': 'power_or_profile_changed'})
            raise PowerChanged('Power supply or platform profile changed during calibration: run it again')


def spot_audit(ctx, lc, n=5):
    """Re-time five pairs already measured in the main run (seeded choice, 1 core), each on the CPU it ran on, and
    compare with their medians."""
    rows = ctx.db.conn.execute(
        """SELECT set_name, case_name, base_ids, new_id, tool, preset, cores, wall_ns FROM job WHERE chain_mode='' AND budget='1c'
           AND stage='encode' AND status='ok' AND clock_anomaly=0 AND split='fresh' AND storage='ram'
           AND ((tool='ndelta' AND preset='-3') OR (tool='zstd' AND preset='-19'))""").fetchall()
    walls = collections.defaultdict(list)
    for r in rows:
        walls[tuple(r[:7])].append(r[7])
    cands = sorted(k for k, v in walls.items() if 20e6 <= statistics.median(v) <= 20e9)
    out = []
    with tempfile.TemporaryDirectory(dir=ctx.ram_dir) as wd:
        for k in random.Random(rb.SEED).sample(cands, min(n, len(cands))):
            sname, case, base, new, tool, preset, cores = k
            it = next(x for x in rb.expand_pairs_from_manifest(sname, case_filter={case})[0] if (x['base_id'], x['new_id']) == (base, new))
            it = stage_item(it, os.path.join(ctx.ram_dir, 'inputs', 'audit'))
            again = []
            for _ in range(3):
                ctx.wait_unpaused()
                r = encode_once(lc, ctx.cg, rb.parse_cpus(cores), it, tool, preset, '1c', wd, 'audit')
                if r['status'] != 'ok':
                    raise RuntimeError(f'Spot audit job {k} failed: {r["status"]} {r["reason"]}')
                again.append(r['wall_ns'])
            out.append({'pair': '|'.join(k[:6]), 'cpu': cores, 'before_ns': int(statistics.median(walls[k])), 'now_ns': int(statistics.median(again)),
                        'ratio': round(statistics.median(again) / statistics.median(walls[k]), 5)})
    return out


def run_end(ctx, lc):
    """Calibration (b): repeat the start baselines of every CPU group that was used; on > 2% drift re-time the flagged
    keys, audit 5 pairs, exit 3."""
    a = ctx.db.latest_calib_start(fixed_mhz=rb.read_actual_fixed_mhz(ctx.ccd0[0]), ccd0_cpus=ctx.ccd0)
    if not a:
        raise RuntimeError('No start calibration for this clock and these CPUs in the database: drift cannot be computed')
    pauses = ctx.sampler.pause_count
    sample = pick_calibration_sample(ctx.ram_dir)
    groups = {'1c': (ctx.ccd0[:1], '1c'), '8c': (ctx.ccd1, '8c')}
    if a.get('allow_ccd1_1c'):
        groups['1c_ccd1'] = (ctx.ccd1[:1], '1c')
    b = {g: ctx.suite(lc, cpus, sample, bud) for g, (cpus, bud) in groups.items()}
    drift = {g: evaluate_drift_unrounded(a[f'a_{g}'], b[g]) for g in groups}
    payload = {'b': b, 'drift': drift, 'passed': all(d['passed'] for d in drift.values())}
    if not payload['passed']:
        again = {g: ctx.suite(lc, *groups[g][:1], sample, groups[g][1], only=set(d['flagged_gt_2pct'])) for g, d in drift.items() if d['flagged_gt_2pct']}
        payload['rerun'] = {g: evaluate_drift_unrounded({k: a[f'a_{g}'][k] for k in v}, v) for g, v in again.items()}
        payload['audit'] = spot_audit(ctx, lc)
    ctx.guard(pauses)
    ctx.db.record_event(ctx.run_id, 'calib_end', payload)
    print('[CALIB END]', json.dumps({k: v for k, v in payload.items() if k != 'b'}, indent=2), flush=True)
    return 0 if payload['passed'] else 3


def run_start(ctx, lc):
    """Heat soak, then (a) isolated baselines, (e) CCD parity, (d1)/(d2) 1-core beside 8-core, (f1)/(f2) 1-core on each CCD."""
    ccd0, ccd1, cg, ram = ctx.ccd0, ctx.ccd1, ctx.cg, ctx.ram_dir
    ctx.wait_unpaused()
    pauses = ctx.sampler.pause_count
    sample = pick_calibration_sample(ram)
    soak = run_heat_soak(ccd0, ccd1, sample, cg, ram, ctx.args.soak_min, ctx.pause_event) if ctx.args.soak_min > 0 else None

    print('[CALIB (a)] isolated baselines...', flush=True)
    a_1c, a_8c = ctx.suite(lc, ccd0[:1], sample, '1c'), ctx.suite(lc, ccd1, sample, '8c')

    print('[CALIB (e)] same 1-core jobs on CCD1...', flush=True)
    e_1c = ctx.suite(lc, ccd1[:1], sample, '1c')
    e_med = statistics.median(e_1c[k]['med_ns'] / a_1c[k]['med_ns'] for k in a_1c)

    # Two or more 1-core jobs on one CCD fight over its L3 cache (first calibration, 2026-12-23), so there is one per CCD.
    def beside(load, cpus, budget, base):
        with BackgroundLoad([load], sample, cg, ram, ctx.pause_event) as bg:
            got = ctx.suite(lc, cpus, sample, budget)
        return evaluate_interference_gate(base, got, bg.problems)

    print('[CALIB (d1)] 8-core job on CCD1 beside a 1-core job on CCD0...', flush=True)
    d1 = beside((ccd0[:1], '1c'), ccd1, '8c', a_8c)
    print('[CALIB (d2)] 1-core job on CCD0 beside an 8-core job on CCD1...', flush=True)
    d2 = beside((ccd1, '8c'), ccd0[:1], '1c', a_1c)
    print('[CALIB (f1)] 1-core job on CCD0 beside one on CCD1...', flush=True)
    f1 = beside((ccd1[:1], '1c'), ccd0[:1], '1c', a_1c)
    print('[CALIB (f2)] 1-core job on CCD1 beside one on CCD0...', flush=True)
    f2 = beside((ccd0[:1], '1c'), ccd1[:1], '1c', e_1c)
    ctx.guard(pauses)

    # Clocks as the run will see them: one busy core on CCD0, and all of CCD1. (The soak keeps six CCD0 cores busy,
    # which lowers their clock.)
    clock = lambda m: statistics.median(v['eff_mhz'] for v in m.values() if v['eff_mhz'])
    f0, f1c = clock(a_1c), clock(e_1c)
    gap_1c = abs(f0 / f1c - 1.0)
    summary = {
        'fixed_mhz': rb.read_actual_fixed_mhz(ccd0[0]), 'ccd0_cpus': ccd0, 'ccd1_cpus': ccd1,
        'f_ccd0_mhz': round(f0, 2), 'f_ccd1_mhz': round((soak or {}).get('ccd1', {}).get('steady_mhz') or clock(a_8c), 2),
        'one_core_clock_ccd1_mhz': round(f1c, 2), 'one_core_clock_gap': round(gap_1c, 5),
        'soak': soak, 'soak_ok': bool(soak and soak['ok']), 'a_1c': a_1c, 'a_8c': a_8c, 'a_1c_ccd1': e_1c,
        'e_parity_med': round(e_med, 4), 'e_pass': abs(e_med - 1.0) <= 0.01,
        'c_recommended_workers': 1, 'd1_interf': d1, 'd2_interf': d2, 'f1_interf': f1, 'f2_interf': f2,
        'allow_phase_m_overlap': bool(soak and soak['ok'] and d1['pass'] and d2['pass']),
        'allow_ccd1_1c': bool(soak and soak['ok'] and abs(e_med - 1.0) <= 0.01 and gap_1c <= 0.01 and f1['pass'] and f2['pass']),
    }
    # at 2.8 GHz the plan accepts a gap between the CCDs: each keeps its own measured clock as its target
    held = bool(soak and soak['ok'] and ((soak['ccd_clock_gap'] or 0) <= 0.01 or summary['fixed_mhz'] <= 2801))
    # only a calibration that passed may be found by the runs that need one
    ctx.db.record_event(ctx.run_id, 'calib_start' if held or ctx.args.skip_machine_assert else 'calib_start_failed', summary)
    print('[CALIB SUMMARY]', json.dumps({k: v for k, v in summary.items() if not k.startswith('a_')}, indent=2), flush=True)
    if not held:
        print('[CALIB] Heat soak did not hold this clock on both CCDs: lower the fixed clock (2.9, then 2.8 GHz) and calibrate again.', flush=True)
        return 2
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', required=True, choices=['start', 'end', 'turbo', 'crosscheck'])
    ap.add_argument('--db', default=os.path.join(rb.FB, 'results', 'bench.sqlite'))
    ap.add_argument('--ram-dir', default='/mnt/fb-ram')
    ap.add_argument('--house', default='0,2')
    ap.add_argument('--ccd0', default='4,6,8,10,12,14')
    ap.add_argument('--ccd1', default='16,18,20,22,24,26,28,30')
    ap.add_argument('--soak-min', type=float, default=15.0)
    ap.add_argument('--no-cgroup', action='store_true')
    ap.add_argument('--no-ac-check', action='store_true')
    ap.add_argument('--skip-machine-assert', action='store_true')
    ap.add_argument('--allow-campaign-change', action='store_true')
    args = ap.parse_args()

    ctx = Ctx(args)
    os.sched_setaffinity(0, set(ctx.house))
    if args.mode == 'turbo':
        if not args.skip_machine_assert:
            assert_turbo_machine(ctx.ccd0[:1] + ctx.ccd1)
    else:
        rb.assert_machine_isolation('ram', ctx.house, ctx.ccd0, ctx.ccd1, skip_assert=args.skip_machine_assert)
    ctx.cg.self_check(ctx.ccd0[:1])
    ctx.cg.self_check(ctx.ccd1)
    lc = rb.LauncherClient()
    rc = 0
    try:
        med_ms, max_rss = lc.self_check(ctx.ccd0[:1], ctx.cg)
        rb.record_run_metadata(ctx.db, ctx.run_id, ctx.house, med_ms, max_rss, notes=f'calibrate mode={args.mode}',
                               require_prereg=not args.skip_machine_assert, freq_cpu=ctx.ccd0[0],
                               allow_campaign_change=args.allow_campaign_change, turbo=(args.mode == 'turbo'))
        os.makedirs(os.path.join(args.ram_dir, 'work'), exist_ok=True)
        ctx.sampler.start()
        try:
            if args.mode == 'crosscheck':
                run_recompress_8c_to_1c_check(ctx.db, ctx.run_id, ctx.cg, ctx.ccd0, ctx.ccd1, args.ram_dir, ctx.wait_unpaused)
            elif args.mode == 'turbo':
                run_turbo(ctx)
            else:
                run = run_start if args.mode == 'start' else run_end
                try:
                    rc = run(ctx, lc)
                except PowerChanged as e:
                    print(f'[CALIB] {e}; trying once more', flush=True)
                    rc = run(ctx, lc)
        finally:
            ctx.sampler.stop()
    finally:
        lc.close()
        ctx.db.close()
    sys.exit(rc)


if __name__ == '__main__':
    main()
