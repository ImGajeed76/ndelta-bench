#!/usr/bin/env python3
"""toolmatrix.py: every tool with its settings, the exact command lines, the limits of each tool and which tool runs on which files.
"""
import os

FB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NDELTA = os.path.join(FB, 'bin', 'ndelta')
TBIN = os.path.join(FB, 'tools-static', 'bin')

ZSTD = os.path.join(TBIN, 'zstd')
BROTLI = os.path.join(TBIN, 'brotli')
XZ = os.path.join(TBIN, 'xz')
XDELTA3 = os.path.join(TBIN, 'xdelta3')
BSDIFF = os.path.join(TBIN, 'bsdiff')
BSPATCH = os.path.join(TBIN, 'bspatch')
HDIFFZ = os.path.join(TBIN, 'hdiffz')
HPATCHZ = os.path.join(TBIN, 'hpatchz')
ZUCCHINI = os.path.join(TBIN, 'zucchini')
RDIFF = os.path.join(TBIN, 'rdiff')
GDELTA = os.path.join(TBIN, 'gdelta')

MIB = 1 << 20
GIB = 1 << 30
BROTLI_MAX_BASE = 48 * MIB
ZSTD_MAX_FILE = 2 * GIB
ZSTD_LONG_SUM = 128 * MIB
XZ_STANDALONE_POLICY_CAP = 256 * MIB

TIMEOUT_1C_ENC_MS = 30 * 60 * 1000
TIMEOUT_8C_ENC_MS = 15 * 60 * 1000
TIMEOUT_DEC_MS = 15 * 60 * 1000

VALID_BUDGETS = ('1c', '8c', '1c-turbo', '8c-turbo')

CONTAINER_SETS = {
    'fresh-zip-family', 'fresh-pkg-zst', 'fresh-pkg-deb-tar',
    'containers38', 'packages10', 'packages170', 'fmtxz40',
}
ZSTD_PKG_SETS = {'fresh-pkg-zst', 'packages10', 'packages170'}
RECOMPRESS_SETS = {'fresh-pkg-zst', 'fresh-pkg-deb-tar', 'packages10', 'packages170', 'fmtxz40'}
HDIFFZ_WD_RAM_SETS = {
    'fresh-elf-x64', 'fresh-pe-x64', 'fresh-arm64',
    'fresh-zip-family', 'fresh-pkg-zst', 'fresh-pkg-deb-tar',
}
EXEC_CASE_PREFIXES = (
    'elf-x64/', 'pe-x64/', 'elf-arm64/', 'macho-arm64/', 'macho-x64/',
    'dex/', 'apk/', 'exec/', 'elf/', 'pe/', 'arm64/', 'macho/',
    'crossover-exec/', 'crossover-zip/',
)
TINY_SKIP_8C_SETS = {'images348'}  # <= 1 MiB tuning-appendix set
TIER4_SENSITIVITY_PREFIXES = ('startup/', 'tiny/', 'edge/', 'shift/')


def normalize_budget(budget):
    """Map ('1c', '8c', '1c-turbo', '8c-turbo') -> core execution budget ('1c' or '8c')."""
    if budget not in VALID_BUDGETS:
        raise ValueError(f'Unknown budget {budget!r}; expected one of {VALID_BUDGETS}')
    return '8c' if budget.startswith('8c') else '1c'


def pool_pids_limit(threads):
    """Task ceiling for tools that start a new worker pool per phase (ndelta, hdiffz, hpatchz): 1 without threads,
    None (recorded only) with threads.

    Pools of several phases can be alive at once (64 tasks seen for ndelta at 8 threads). The cpuset holds the job to
    its cores however many there are.
    """
    return 1 if threads == 1 else None


# Rows rejected only for a task ceiling that pool_pids_limit no longer sets. They stay in the database, but resume and
# analysis skip them, so their jobs are run again.
VOID_ROW = ("(status = 'error' AND IFNULL(reason, '') LIKE 'pids_peak=%' AND IFNULL(threads_requested, 0) > 1 "
            "AND tool IN ('ndelta', 'hdiffz'))")


def next_pow2(n):
    if n <= 1:
        return 1
    return 1 << (n - 1).bit_length()


def xdelta3_window(base_sz):
    return min(max(next_pow2(max(base_sz, 1)), 1 * MIB), 2 * GIB)


def is_exec_or_apk_case(set_name, case_name):
    if set_name in ('fresh-elf-x64', 'fresh-pe-x64', 'fresh-arm64', 'exec13', 'largebin16'):
        return True
    return case_name.startswith(EXEC_CASE_PREFIXES)


def is_recompress_candidate(set_name, case_name, base_path, new_path):
    if set_name not in RECOMPRESS_SETS and not case_name.startswith(('pkg-zst', 'tar-gz', 'tar-xz', 'package/', 'xz/')):
        return False
    try:
        hb = open(base_path, 'rb').read(6)
        hn = open(new_path, 'rb').read(6)
        magics = (b'\x28\xb5\x2f\xfd', b'\x1f\x8b', b'\xfd7zXZ\x00')
        return any(hb.startswith(m) for m in magics) and any(hn.startswith(m) for m in magics)
    except OSError:
        return False


def presets_for_pair(set_name, case_name, base_path, new_path, budget, storage='ram', case_meta=None):
    """Return list of (tool, preset) tuples scheduled for this (pair, budget)."""
    core_b = normalize_budget(budget)
    is_8c = (core_b == '8c')
    out = []

    if storage == 'disk':
        out += [('ndelta', '-1'), ('ndelta', '-3-stream')]
        out += [('hdiffz', 'fast'), ('hdiffz', 'WD-disk')]
        out += [('zstd', '-3')]  # tool_limit enforced if > 2 GiB
        if not is_8c:
            out += [('xdelta3', 'fast'), ('xdelta3', 'def'), ('rdiff', 'default')]
        return out

    if set_name == 'tier3-crossover':
        out += [('ndelta', '-3'), ('ndelta', '-3-stream'), ('ndelta', '-1')]
        out += [('hdiffz', 'fast'), ('hdiffz', 'WD-ram'), ('zstd', '-3'), ('zstd', '-19')]
        if not is_8c:
            out += [('xdelta3', 'fast'), ('xdelta3', 'def')]
        return out

    if is_8c and set_name in TINY_SKIP_8C_SETS:
        return []

    for lvl in range(7):
        out.append(('ndelta', f'-{lvl}'))
    if set_name in CONTAINER_SETS:
        out.append(('ndelta', '-3-nocont'))
    if set_name in ZSTD_PKG_SETS:
        out.append(('ndelta', '-5-zstdhigh'))

    out += [('hdiffz', 'fast'), ('hdiffz', 'def'), ('hdiffz', 'max')]
    if set_name in HDIFFZ_WD_RAM_SETS:
        out.append(('hdiffz', 'WD-ram'))

    out += [('zstd', '-3'), ('zstd', '-9'), ('zstd', '-19'), ('zstd', '-22')]

    if is_recompress_candidate(set_name, case_name, base_path, new_path):
        out.append(('recompress', 'v2'))

    if not is_8c:
        out += [('xdelta3', 'fast'), ('xdelta3', 'def'), ('xdelta3', 'max')]
        out += [('brotli', '-q5'), ('brotli', '-q9'), ('brotli', '-q11')]
        out += [('bsdiff', 'default')]
        if is_exec_or_apk_case(set_name, case_name):
            out.append(('zucchini', 'xz-9e'))

        # Tier 4 integrity & --long sensitivity presets
        is_sens = bool((case_meta or {}).get('sensitivity')) or case_name.startswith(TIER4_SENSITIVITY_PREFIXES)
        if set_name == 'tier4-stress' and is_sens:
            out += [('ndelta', '-3-nocheck'), ('xdelta3', 'def-armored'), ('zstd', '-19-nocheck'), ('zstd', '-19-forcelong')]

        if not set_name.startswith(('fresh-', 'tier3-', 'tier4-')):
            out.append(('gdelta', 'zstd'))

    return out


# (tool, preset) pairs measured on chains; git-repack is a size-only storage baseline on text chains.
TEXT_CHAIN_PEERS = (
    ('zstd', '-3'), ('zstd', '-19'), ('xdelta3', 'def'), ('brotli', '-q11'), ('hdiffz', 'fast'), ('hdiffz', 'max'),
)
BIN_CHAIN_TOOLS = (
    ('ndelta', '-1'), ('ndelta', '-3'), ('ndelta', '-5'), ('hdiffz', 'fast'), ('hdiffz', 'max'),
    ('zstd', '-3'), ('zstd', '-19'), ('xdelta3', 'def'),
)
THREADED_TOOLS = ('ndelta', 'hdiffz', 'zstd')

# Final-phase Turbo + SMT spot-check: two pairs from different projects of each set
TURBO_SETS = ('fresh-source', 'fresh-doc', 'fresh-data', 'fresh-elf-x64', 'fresh-pe-x64', 'fresh-zip-family',
              'fresh-pkg-zst', 'fresh-pkg-deb-tar', 'fresh-media-font')
TURBO_TOOLS = (('ndelta', '-1'), ('ndelta', '-3'), ('ndelta', '-5'), ('hdiffz', 'fast'), ('hdiffz', 'max'), ('zstd', '-3'), ('zstd', '-19'))


def chain_tool_modes(is_bin_chain, budget):
    """Every (tool, preset, mode) measured on one chain at this budget."""
    is_8c = normalize_budget(budget) == '8c'
    if is_bin_chain:
        return [(t, p, 'prev_only') for t, p in BIN_CHAIN_TOOLS if not is_8c or t in THREADED_TOOLS]
    out = [] if is_8c else [('git-repack', 'w250-d50', 'git_repack')]
    out += [('ndelta', f'-{lvl}', mode) for lvl in (1, 3, 5, 6) for mode in ('prev_only', 'history16')]
    out += [(t, p, mode) for t, p in TEXT_CHAIN_PEERS if not is_8c or t in THREADED_TOOLS for mode in ('prev_only', 'joined16')]
    return out


def standalone_presets_for_set(set_name, budget, storage='ram'):
    """No-delta baselines run ONCE per unique NEW hash per (set, split, budget)."""
    core_b = normalize_budget(budget)
    if storage == 'disk':
        return [('standalone', 'zstd-3')]
    if core_b == '8c' and set_name in TINY_SKIP_8C_SETS:
        return []
    out = [('standalone', 'zstd-3'), ('standalone', 'zstd-19')]
    if core_b == '1c':
        out.append(('standalone', 'xz-9e'))
    return out


def check_preflight_limit(tool, preset, base_sz, new_sz):
    """Return (status, reason) if job hits a genuine tool_limit or explicit policy_skip, else (None, None)."""
    if tool == 'brotli' and base_sz > BROTLI_MAX_BASE:
        return ('tool_limit', f'brotli_base_gt_48mib:{base_sz}')
    if tool == 'zstd' and max(base_sz, new_sz) > ZSTD_MAX_FILE:
        return ('tool_limit', f'zstd_file_gt_2gib:{max(base_sz, new_sz)}')
    if tool == 'bsdiff' and (base_sz == 0 or new_sz == 0):
        return ('tool_limit', f'bsdiff_empty_input_mmap_einval:b={base_sz},n={new_sz}')
    if tool == 'standalone' and preset == 'xz-9e' and new_sz > XZ_STANDALONE_POLICY_CAP:
        return ('policy_skip', f'standalone_xz_gt_256mib:{new_sz}')
    return (None, None)


def build_command(tool, preset, stage, budget, base_p, new_p, delta_p, out_p, base_sz, new_sz):
    """Return command descriptor dict for single-step or multi-step native tools."""
    core_b = normalize_budget(budget)
    is_8c = (core_b == '8c')
    t = 8 if is_8c else 1
    z_tflag = '-T8' if is_8c else '--single-thread'
    use_long = (base_sz + new_sz) > ZSTD_LONG_SUM

    if tool == 'ndelta':
        if stage == 'encode':
            argv = [NDELTA, 'encode']
            if preset.startswith('-') and preset[1:].isdigit():
                argv += [preset, '--check']
            elif preset == '-3-nocont':
                argv += ['-3', '--no-containers', '--check']
            elif preset == '-5-zstdhigh':
                argv += ['-5', '--zstd-high', '--check']
            elif preset == '-3-stream':
                argv += ['-3', '--stream', '--check']
            elif preset == '-3-nocheck':
                argv += ['-3']
            else:
                raise ValueError(f'unknown ndelta preset {preset}')
            argv += ['--threads', str(t), base_p, new_p, '-o', delta_p]
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': delta_p,
                    'threads_req': t, 'pids_limit': pool_pids_limit(t)}
        else:
            argv = [NDELTA, 'decode', '--threads', str(t), base_p, delta_p, '-o', out_p]
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': out_p,
                    'threads_req': t, 'pids_limit': pool_pids_limit(t)}

    if tool == 'hdiffz':
        if stage == 'encode':
            if preset == 'fast':
                argv = [HDIFFZ, '-f', '-d', '-s-64', '-SD', '-c-zstd-3', f'-p-{t}', base_p, new_p, delta_p]
            elif preset == 'def':
                argv = [HDIFFZ, '-f', '-d', '-c-zstd', f'-p-{t}', base_p, new_p, delta_p]
            elif preset == 'max':
                argv = [HDIFFZ, '-f', '-d', '-m', '-SD', '-c-zstd-21-24', f'-p-{t}', base_p, new_p, delta_p]
            elif preset == 'WD-ram':
                argv = [HDIFFZ, '-f', '-d', '-m', '-WD', '-w-64m-256k', '-c-zstd-21-24', f'-p-{t}', base_p, new_p, delta_p]
            elif preset == 'WD-disk':
                argv = [HDIFFZ, '-f', '-d', '-s-64', '-WD', '-w-64m-256k', '-c-zstd-3', f'-p-{t}', base_p, new_p, delta_p]
            else:
                raise ValueError(f'unknown hdiffz preset {preset}')
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': delta_p,
                    'threads_req': t, 'pids_limit': pool_pids_limit(t)}
        else:
            dt = 1 if (preset == 'def' or not is_8c) else 5
            argv = [HPATCHZ, '-f', f'-p-{dt}', base_p, delta_p, out_p]
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': out_p,
                    'threads_req': dt, 'pids_limit': pool_pids_limit(dt)}

    if tool == 'zstd':
        force_long = (preset == '-19-forcelong')
        no_check = (preset == '-19-nocheck')
        need_long = use_long or force_long
        if stage == 'encode':
            argv = [ZSTD, '-q', '-f', z_tflag]
            if preset == '-22':
                argv += ['--ultra', '-22']
            elif preset in ('-19-nocheck', '-19-forcelong'):
                argv.append('-19')
            else:
                argv.append(preset)
            if no_check:
                argv.append('--no-check')
            if need_long:
                argv.append('--long=31')
            argv += [f'--patch-from={base_p}', new_p, '-o', delta_p]
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': delta_p,
                    'threads_req': t, 'pids_limit': (1 if t == 1 else 10)}
        else:
            argv = [ZSTD, '-d', '-q', '-f']
            if need_long:
                argv += ['--long=31', '--memory=2048MB']
            argv += [f'--patch-from={base_p}', delta_p, '-o', out_p]
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': out_p,
                    'threads_req': 1, 'pids_limit': 3}

    if tool == 'xdelta3':
        w = str(xdelta3_window(base_sz))
        if stage == 'encode':
            if preset == 'fast':
                argv = [XDELTA3, '-e', '-f', '-1', '-S', 'none', '-a', '-A=', '-D', '-R', '-B', w, '-s', base_p, new_p, delta_p]
            elif preset == 'def':
                argv = [XDELTA3, '-e', '-f', '-a', '-A=', '-D', '-R', '-B', w, '-s', base_p, new_p, delta_p]
            elif preset == 'def-armored':
                argv = [XDELTA3, '-e', '-f', '-D', '-R', '-B', w, '-s', base_p, new_p, delta_p]
            elif preset == 'max':
                argv = [XDELTA3, '-e', '-f', '-9', '-S', 'lzma', '-a', '-A=', '-D', '-R', '-B', w, '-s', base_p, new_p, delta_p]
            else:
                raise ValueError(f'unknown xdelta3 preset {preset}')
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': delta_p,
                    'threads_req': 1, 'pids_limit': 1}
        else:
            argv = [XDELTA3, '-d', '-f', '-D', '-R', '-B', w, '-s', base_p, delta_p, out_p]
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': out_p,
                    'threads_req': 1, 'pids_limit': 1}

    if tool == 'brotli':
        q = preset.removeprefix('-q')
        if stage == 'encode':
            argv = [BROTLI, '-q', q, '--large_window=30', '-f', '-D', base_p, '-o', delta_p, new_p]
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': delta_p,
                    'threads_req': 1, 'pids_limit': 1}
        else:
            argv = [BROTLI, '-d', '--large_window=30', '-f', '-D', base_p, '-o', out_p, delta_p]
            return {'kind': 'single', 'argv': argv, 'stdin': '-', 'stdout': '-', 'fresh': out_p,
                    'threads_req': 1, 'pids_limit': 1}

    if tool == 'bsdiff':
        if stage == 'encode':
            return {'kind': 'single', 'argv': [BSDIFF, base_p, new_p, delta_p], 'stdin': '-', 'stdout': '-', 'fresh': delta_p,
                    'threads_req': 1, 'pids_limit': 1}
        else:
            return {'kind': 'single', 'argv': [BSPATCH, base_p, out_p, delta_p], 'stdin': '-', 'stdout': '-', 'fresh': out_p,
                    'threads_req': 1, 'pids_limit': 1}

    if tool == 'gdelta':
        if stage == 'encode':
            return {'kind': 'single', 'argv': [GDELTA, 'encode', '-q', '-f', '-y', '-c', 'zstd', base_p, new_p, '-o', delta_p],
                    'stdin': '-', 'stdout': '-', 'fresh': delta_p, 'threads_req': 1, 'pids_limit': 2}
        else:
            return {'kind': 'single', 'argv': [GDELTA, 'decode', '-q', '-f', base_p, delta_p, '-o', out_p],
                    'stdin': '-', 'stdout': '-', 'fresh': out_p, 'threads_req': 1, 'pids_limit': 2}

    if tool == 'standalone':
        if preset in ('zstd-3', 'zstd-19'):
            lvl = '-' + preset.split('-')[1]
            if stage == 'encode':
                return {'kind': 'single', 'argv': [ZSTD, '-q', '-f', z_tflag, lvl, new_p, '-o', delta_p],
                        'stdin': '-', 'stdout': '-', 'fresh': delta_p,
                        'threads_req': t, 'pids_limit': (1 if t == 1 else 10)}
            else:
                return {'kind': 'single', 'argv': [ZSTD, '-d', '-q', '-f', delta_p, '-o', out_p],
                        'stdin': '-', 'stdout': '-', 'fresh': out_p, 'threads_req': 1, 'pids_limit': 3}
        if preset == 'xz-9e':
            if stage == 'encode':
                return {'kind': 'single', 'argv': [XZ, '-T1', '-9e', '-c', new_p],
                        'stdin': '-', 'stdout': delta_p, 'fresh': delta_p, 'threads_req': 1, 'pids_limit': 1}
            else:
                return {'kind': 'single', 'argv': [XZ, '-T1', '-d', '-c', delta_p],
                        'stdin': '-', 'stdout': out_p, 'fresh': out_p, 'threads_req': 1, 'pids_limit': 1}

    if tool in ('zucchini', 'recompress', 'rdiff'):
        return {'kind': tool, 'threads_req': t}

    raise ValueError(f'unknown tool/preset {tool}/{preset}')
