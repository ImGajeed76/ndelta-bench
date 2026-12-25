#!/usr/bin/env python3
"""recompress_v2.py: unpacks both archives, makes a patch of the contents with zstd, and packs the result again byte for byte.

  - Under 1c, outer zstd search tries BOTH `--single-thread` (pids<=1) and `-T1` (pids<=2) so
    Arch `.pkg.tar.zst` (zstd MT path) reproduces byte-for-byte on 1 core.
  - Frame-type-first ordering on both 1c and 8c (checks content-size flag first, tries matching
    mode before non-matching mode).
  - Strict deadline enforcement (no 1-second grace extension past timeout_ms).
  - Propagates OOM, timeout, pids_violation, and exec failures immediately (never masks as miss).
  - Honest xz search order (`-T1` then `-T2` on 8c) and honest `1c_mt_xz_unsupported` label ONLY
    when `xz --list` (run via launcher inside deadline) confirms blocks > 1.
  - Charges required gzip splicing & delta assembly wall time explicitly; records expanded argvs,
    `known_level_ns` (no confirm), and `win_outer_ns` (confirm pass) numerically.
  - Cleans up all temp files in try/finally.

Delta wire format (all bytes charged to delta_bytes):
  [0..2]  magic b'RC'
  [2]     fmt: 0=zstd, 1=gzip, 2=xz
  [3]     flags: bit0=delta_long31, bit1=zstd_file_arg, bit2=outer_t8, bit3=outer_t2, bit4=xz_extreme, bit5=outer_t1
  [4]     level: uint8 (1..22 for zstd, 1..9 for gzip, 0..9 for xz)
  [5..7]  hdr_len: uint16 big-endian (stored RFC 1952 gzip header bytes, 0 for zstd/xz)
  [7..7+hdr_len]  stored header bytes
  [7+hdr_len..]   zstd --patch-from delta bytes
"""
import os, struct, time

TOOLS_BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools-static', 'bin')
ZSTD = os.path.join(TOOLS_BIN, 'zstd')
XZ = os.path.join(TOOLS_BIN, 'xz')
GZIP = os.path.join(TOOLS_BIN, 'gzip')

FMT_ZSTD, FMT_GZIP, FMT_XZ = 0, 1, 2
F_LONG31 = 1 << 0
F_FILEARG = 1 << 1
F_OUTER_T8 = 1 << 2
F_OUTER_T2 = 1 << 3
F_XZ_EXTREME = 1 << 4
F_OUTER_T1 = 1 << 5

ZSTD_LEVELS = (20, 19, 22, 3, 21, 18, 17, 16, 15, 12, 9, 6, 1)
GZIP_LEVELS = (6, 9, 1, 2, 3, 4, 5, 7, 8)
XZ_LEVELS = [(6, False), (9, False)] + [(k, False) for k in (0, 1, 2, 3, 4, 5, 7, 8)] + [(6, True), (9, True)]
TWO_GIB = 2 * 1024 * 1024 * 1024
LONG_THRESH = 128 * 1024 * 1024


def detect_fmt(path):
    with open(path, 'rb') as f:
        head = f.read(6)
    if head.startswith(b'\x28\xb5\x2f\xfd'):
        return FMT_ZSTD
    if head.startswith(b'\x1f\x8b'):
        return FMT_GZIP
    if head.startswith(b'\xfd7zXZ\x00'):
        return FMT_XZ
    return None


def parse_gzip_header(data):
    """Parse exact RFC 1952 gzip header length so header bytes can be preserved verbatim."""
    if len(data) < 10 or data[:2] != b'\x1f\x8b':
        raise ValueError('not gzip')
    flg = data[3]
    pos = 10
    if flg & 0x04:  # FEXTRA
        xlen = struct.unpack_from('<H', data, pos)[0]
        pos += 2 + xlen
    if flg & 0x08:  # FNAME
        pos = data.index(0, pos) + 1
    if flg & 0x10:  # FCOMMENT
        pos = data.index(0, pos) + 1
    if flg & 0x02:  # FHCRC
        pos += 2
    return data[:pos]


def zstd_has_content_size(path):
    """Inspect zstd frame header descriptor byte to prioritize file-arg vs pipe mode."""
    with open(path, 'rb') as f:
        h = f.read(6)
    if len(h) < 5 or h[:4] != b'\x28\xb5\x2f\xfd':
        return False
    fhd = h[4]
    fcs_flag = (fhd >> 6) & 0x3
    single_seg = (fhd >> 5) & 0x1
    return (fcs_flag != 0) or (single_seg != 0)


def decompress_argv(fmt, src):
    if fmt == FMT_ZSTD:
        return [ZSTD, '-d', '-q', '-c', '--long=31', '--memory=2048MB', src], 3
    if fmt == FMT_GZIP:
        return [GZIP, '-d', '-c', src], 1
    if fmt == FMT_XZ:
        return [XZ, '-d', '-c', '-T1', src], 1
    raise ValueError(f'bad fmt {fmt}')


def outer_compress_spec(fmt, flags, level, src, dst):
    """Return (argv, stdin_path, stdout_path, pids_limit)."""
    if fmt == FMT_ZSTD:
        if flags & F_OUTER_T8:
            tflag, pids_lim = '-T8', 10
        elif flags & F_OUTER_T1:
            tflag, pids_lim = '-T1', 2
        else:
            tflag, pids_lim = '--single-thread', 1
        lvl_args = ['--ultra', f'-{level}'] if level >= 20 else [f'-{level}']
        if flags & F_FILEARG:
            return ([ZSTD, '-q', '-f', tflag] + lvl_args + [src, '-o', dst], '-', '-', pids_lim)
        else:
            return ([ZSTD, '-q', '-c', tflag] + lvl_args, src, dst, pids_lim)
    if fmt == FMT_GZIP:
        return ([GZIP, '-n', '-c', f'-{level}'], src, dst, 1)
    if fmt == FMT_XZ:
        tflag = '-T2' if (flags & F_OUTER_T2) else '-T1'
        pids_lim = 4 if (flags & F_OUTER_T2) else 1
        lflag = f'-{level}e' if (flags & F_XZ_EXTREME) else f'-{level}'
        return ([XZ, '-c', tflag, lflag], src, dst, pids_lim)
    raise ValueError(f'bad fmt {fmt}')


def splice_gzip(orig_hdr, gz_path, out_path):
    """Splice stored RFC 1952 header onto `gzip -n` compressed stream (replacing 10-byte minimal header)."""
    raw = open(gz_path, 'rb').read()
    with open(out_path, 'wb') as f:
        f.write(orig_hdr)
        f.write(raw[10:])


def _fatal_status(r):
    """Classify fatal step outcome (timeout / oom / pids_violation / exec error) before codec miss."""
    if r['timed_out']:
        return 'timeout', 'step_timeout'
    cg = r.get('cg') or {}
    if cg.get('oom_events', 0) > 0 or r['code'] == 137:
        return 'oom', f'oom_events={cg.get("oom_events", 0)}_rc={r["code"]}'
    if r.get('pids_violation'):
        return 'error', r['pids_violation']
    if r['code'] >= 122:  # launcher failure, or 128 + the signal that killed the tool: never an ordinary codec miss
        return 'error', f'launcher_or_signal_rc_{r["code"]}'
    return None, None


def run_encode(runner, base_path, new_path, delta_path, work_dir, budget_8c, timeout_ms):
    """Execute recompress_v2 encode using `runner(argv, stdin, stdout, fresh, timeout_ms, pids_lim)` callback."""
    fmt_b = detect_fmt(base_path)
    fmt_n = detect_fmt(new_path)
    if fmt_b is None or fmt_n is None:
        return {'status': 'unsupported', 'reason': 'not_zstd_gzip_xz', 'argv_list': []}

    b_plain = os.path.join(work_dir, 'rc_b.plain')
    n_plain = os.path.join(work_dir, 'rc_n.plain')
    cand_out = os.path.join(work_dir, 'rc_cand.out')
    cand_spliced = os.path.join(work_dir, 'rc_cand.spliced')
    patch_out = os.path.join(work_dir, 'rc_patch.zst')
    xz_list_out = os.path.join(work_dir, 'rc_xz.list')
    temps = [b_plain, n_plain, cand_out, cand_spliced, patch_out, xz_list_out]

    tot_wall = 0
    tot_user = 0
    tot_sys = 0
    max_rss = 0
    sum_dref = 0
    sum_ddel = 0
    argv_list = []

    def make_ret(status, reason, extra=None):
        d = {
            'status': status, 'reason': reason, 'wall_ns': tot_wall,
            'user_ns': tot_user, 'sys_ns': tot_sys, 'ru_maxrss_kib': max_rss,
            'sum_dref': sum_dref, 'sum_ddel': sum_ddel, 'argv_list': argv_list,
        }
        if extra:
            d.update(extra)
        return d

    def step(argv, stdin='-', stdout='-', fresh='-', pids_lim=3):
        nonlocal tot_wall, tot_user, tot_sys, max_rss, sum_dref, sum_ddel
        if timeout_ms > 0:
            rem_ms = timeout_ms - (tot_wall // 1_000_000)
            if rem_ms <= 0:
                return {'code': 124, 'timed_out': True, 'wall_ns': 0, 'user_ns': 0, 'sys_ns': 0,
                        'ru_maxrss_kib': 0, 'sum_dref': 0, 'sum_ddel': 0, 'cg': {}, 'pids_violation': None}
        else:
            rem_ms = 0
        argv_list.append(argv)
        r = runner(argv, stdin=stdin, stdout=stdout, fresh=fresh, timeout_ms=rem_ms, pids_lim=pids_lim)
        tot_wall += r['wall_ns']
        tot_user += r['user_ns']
        tot_sys += r['sys_ns']
        if r['ru_maxrss_kib'] > max_rss:
            max_rss = r['ru_maxrss_kib']
        sum_dref += r['sum_dref']
        sum_ddel += r['sum_ddel']
        return r

    try:
        # 1. Decompress BASE and NEW to plain tar/stream
        ab, pb = decompress_argv(fmt_b, base_path)
        r_db = step(ab, stdout=b_plain, fresh=b_plain, pids_lim=pb)
        fst, fr = _fatal_status(r_db)
        if fst:
            return make_ret(fst, f'decompress_base_{fr}')
        if r_db['code'] != 0:
            return make_ret('reconstruct_fail', f'decompress_base_rc_{r_db["code"]}')
        dec_base_ns = r_db['wall_ns']

        an, pn = decompress_argv(fmt_n, new_path)
        r_dn = step(an, stdout=n_plain, fresh=n_plain, pids_lim=pn)
        fst, fr = _fatal_status(r_dn)
        if fst:
            return make_ret(fst, f'decompress_new_{fr}')
        if r_dn['code'] != 0:
            return make_ret('reconstruct_fail', f'decompress_new_rc_{r_dn["code"]}')
        dec_new_ns = r_dn['wall_ns']

        sz_b = os.path.getsize(b_plain)
        sz_n = os.path.getsize(n_plain)
        if max(sz_b, sz_n) > TWO_GIB:
            return make_ret('tool_limit', 'expanded_exceeds_2gib_zstd_limit')

        # 2. Search exact outer recompression recipe
        t_read0 = time.monotonic_ns()
        want_bytes = open(new_path, 'rb').read()
        orig_hdr = parse_gzip_header(want_bytes) if fmt_n == FMT_GZIP else b''
        tot_wall += time.monotonic_ns() - t_read0
        found = None
        win_outer_ns = 0

        candidates = []
        if fmt_n == FMT_ZSTD:
            cs = zstd_has_content_size(new_path)
            # Frame-type-first ordering: check matching frame type across thread modes BEFORE non-matching type
            modes = [F_FILEARG, 0] if cs else [0, F_FILEARG]
            # Under 1c: try -T1 (Arch/zstd MT path, 1 worker) AND --single-thread
            tmodes = [F_OUTER_T8, 0] if budget_8c else [F_OUTER_T1, 0]
            for mm in modes:
                for tm_f in tmodes:
                    for lvl in ZSTD_LEVELS:
                        candidates.append((tm_f | mm, lvl))
        elif fmt_n == FMT_GZIP:
            for lvl in GZIP_LEVELS:
                candidates.append((0, lvl))
        elif fmt_n == FMT_XZ:
            tmodes = [0, F_OUTER_T2] if budget_8c else [0]
            for tm_f in tmodes:
                for lvl, ext in XZ_LEVELS:
                    candidates.append((tm_f | (F_XZ_EXTREME if ext else 0), lvl))

        for flags, lvl in candidates:
            argv, sin, sout, plim = outer_compress_spec(fmt_n, flags, lvl, n_plain, cand_out)
            r_c = step(argv, stdin=sin, stdout=sout, fresh=cand_out, pids_lim=plim)
            fst, fr = _fatal_status(r_c)
            if fst:
                return make_ret(fst, f'outer_search_{fr}')
            if r_c['code'] != 0:  # every level is a valid request, so this is a broken run and not a missing recipe
                return make_ret('error', f'outer_search_rc_{r_c["code"]}:{" ".join(argv[1:4])}')
            t_cmp0 = time.monotonic_ns()
            if fmt_n == FMT_GZIP:
                splice_gzip(orig_hdr, cand_out, cand_spliced)
                got_bytes = open(cand_spliced, 'rb').read()
            else:
                got_bytes = open(cand_out, 'rb').read()
            same = (got_bytes == want_bytes)
            cmp_ns = time.monotonic_ns() - t_cmp0
            tot_wall += cmp_ns
            if same:
                found = (flags, lvl)
                win_outer_ns = r_c['wall_ns'] + cmp_ns
                break

        if found is None:
            reason = 'no_exact_recompress_recipe'
            if fmt_n == FMT_XZ and not budget_8c:
                # Classify as 1c_mt_xz_unsupported ONLY if xz --list confirms > 1 block;
                # propagate timeout/OOM/pids_violation/probe failure cleanly instead of masking!
                r_xl = step([XZ, '--list', '--robot', new_path], stdout=xz_list_out, fresh=xz_list_out, pids_lim=1)
                fst, fr = _fatal_status(r_xl)
                if fst:
                    return make_ret(fst, f'xz_list_probe_{fr}')
                if r_xl['code'] != 0 or not os.path.exists(xz_list_out):
                    return make_ret('error', f'xz_list_probe_rc_{r_xl["code"]}')
                for ln in open(xz_list_out, errors='replace'):
                    if ln.startswith('file\t'):
                        try:
                            if int(ln.split('\t')[2]) > 1:
                                reason = '1c_mt_xz_unsupported'
                        except (ValueError, IndexError):
                            pass
                        break
            return make_ret('reconstruct_fail', reason)

        flags, lvl = found
        use_long = (sz_b + sz_n) > LONG_THRESH
        if use_long:
            flags |= F_LONG31

        # 3. Delta-compress plain streams with zstd -19 --patch-from (decoupled threading)
        tflag = '-T8' if budget_8c else '--single-thread'
        delta_argv = [ZSTD, '-q', '-f', tflag, '-19']
        if use_long:
            delta_argv.append('--long=31')
        delta_argv += [f'--patch-from={b_plain}', n_plain, '-o', patch_out]
        r_p = step(delta_argv, fresh=patch_out, pids_lim=(10 if budget_8c else 1))
        fst, fr = _fatal_status(r_p)
        if fst:
            return make_ret(fst, f'delta_encode_{fr}')
        if r_p['code'] != 0:
            return make_ret('error', f'zstd_patch_rc_{r_p["code"]}')

        # 4. Assemble final self-describing delta file (charged to wall_ns & delta_bytes)
        t_asm0 = time.monotonic_ns()
        patch_bytes = open(patch_out, 'rb').read()
        with open(delta_path, 'wb') as out:
            out.write(b'RC')
            out.write(struct.pack('>BBBH', fmt_n, flags, lvl, len(orig_hdr)))
            if orig_hdr:
                out.write(orig_hdr)
            out.write(patch_bytes)
        asm_ns = time.monotonic_ns() - t_asm0
        tot_wall += asm_ns
        if timeout_ms > 0 and (tot_wall // 1_000_000) > timeout_ms:
            return make_ret('timeout', 'encode_deadline_after_assembly')

        # known_level_ns = decompress base + decompress new + delta encode + assembly (no outer confirm);
        # known_level_confirm_ns = known_level_ns + win_outer_ns (if producer verifies exact recipe match)
        known_level_ns = dec_base_ns + dec_new_ns + r_p['wall_ns'] + asm_ns
        return make_ret('ok', f'fmt={fmt_n} flags={flags:#x} lvl={lvl} hdr={len(orig_hdr)} known_ns={known_level_ns} win_outer_ns={win_outer_ns}', {
            'known_level_ns': known_level_ns,
            'win_outer_ns': win_outer_ns,
            'delta_bytes': os.path.getsize(delta_path),
        })
    finally:
        for tp in temps:
            if os.path.exists(tp):
                try:
                    os.remove(tp)
                except OSError:
                    pass


def run_decode(runner, base_path, delta_path, out_path, work_dir, timeout_ms):
    """Execute recompress_v2 decode using ONLY base_path + delta_path via C launcher."""
    fmt_b = detect_fmt(base_path)
    if fmt_b is None:
        return {'status': 'error', 'reason': 'base_not_supported', 'argv_list': []}

    t_parse0 = time.monotonic_ns()
    data = open(delta_path, 'rb').read()
    if len(data) < 7 or data[:2] != b'RC':
        return {'status': 'error', 'reason': 'bad_delta_magic', 'argv_list': []}
    fmt_n, flags, lvl, hdr_len = struct.unpack_from('>BBBH', data, 2)
    orig_hdr = data[7:7 + hdr_len]
    patch_bytes = data[7 + hdr_len:]

    b_plain = os.path.join(work_dir, 'rc_dec_b.plain')
    p_file = os.path.join(work_dir, 'rc_dec_p.zst')
    n_plain = os.path.join(work_dir, 'rc_dec_n.plain')
    gz_tmp = os.path.join(work_dir, 'rc_dec_gz.tmp')
    temps = [b_plain, p_file, n_plain, gz_tmp]

    tot_wall = 0
    tot_user = 0
    tot_sys = 0
    max_rss = 0
    sum_dref = 0
    sum_ddel = 0
    argv_list = []

    def make_ret(status, reason):
        return {
            'status': status, 'reason': reason, 'wall_ns': tot_wall,
            'user_ns': tot_user, 'sys_ns': tot_sys, 'ru_maxrss_kib': max_rss,
            'sum_dref': sum_dref, 'sum_ddel': sum_ddel, 'argv_list': argv_list,
        }

    def step(argv, stdin='-', stdout='-', fresh='-', pids_lim=3):
        nonlocal tot_wall, tot_user, tot_sys, max_rss, sum_dref, sum_ddel
        if timeout_ms > 0:
            rem_ms = timeout_ms - (tot_wall // 1_000_000)
            if rem_ms <= 0:
                return {'code': 124, 'timed_out': True, 'wall_ns': 0, 'user_ns': 0, 'sys_ns': 0,
                        'ru_maxrss_kib': 0, 'sum_dref': 0, 'sum_ddel': 0, 'cg': {}, 'pids_violation': None}
        else:
            rem_ms = 0
        argv_list.append(argv)
        r = runner(argv, stdin=stdin, stdout=stdout, fresh=fresh, timeout_ms=rem_ms, pids_lim=pids_lim)
        tot_wall += r['wall_ns']
        tot_user += r['user_ns']
        tot_sys += r['sys_ns']
        if r['ru_maxrss_kib'] > max_rss:
            max_rss = r['ru_maxrss_kib']
        sum_dref += r['sum_dref']
        sum_ddel += r['sum_ddel']
        return r

    try:
        open(p_file, 'wb').write(patch_bytes)
        tot_wall += (time.monotonic_ns() - t_parse0)

        ab, pb = decompress_argv(fmt_b, base_path)
        r_db = step(ab, stdout=b_plain, fresh=b_plain, pids_lim=pb)
        fst, fr = _fatal_status(r_db)
        if fst:
            return make_ret(fst, f'dec_base_{fr}')
        if r_db['code'] != 0:
            return make_ret('error', f'dec_base_rc_{r_db["code"]}')

        zdec = [ZSTD, '-d', '-q', '-f']
        if flags & F_LONG31:
            zdec += ['--long=31', '--memory=2048MB']
        zdec += [f'--patch-from={b_plain}', p_file, '-o', n_plain]
        r_zp = step(zdec, fresh=n_plain, pids_lim=3)
        fst, fr = _fatal_status(r_zp)
        if fst:
            return make_ret(fst, f'dec_zstd_{fr}')
        if r_zp['code'] != 0:
            return make_ret('error', f'dec_zstd_rc_{r_zp["code"]}')

        target = gz_tmp if fmt_n == FMT_GZIP else out_path
        argv, sin, sout, plim = outer_compress_spec(fmt_n, flags, lvl, n_plain, target)
        r_o = step(argv, stdin=sin, stdout=sout, fresh=target, pids_lim=plim)
        fst, fr = _fatal_status(r_o)
        if fst:
            return make_ret(fst, f'dec_outer_{fr}')
        if r_o['code'] != 0:
            return make_ret('error', f'dec_outer_rc_{r_o["code"]}')

        if fmt_n == FMT_GZIP:
            t_sp0 = time.monotonic_ns()
            splice_gzip(orig_hdr, gz_tmp, out_path)
            tot_wall += (time.monotonic_ns() - t_sp0)

        if timeout_ms > 0 and (tot_wall // 1_000_000) > timeout_ms:
            return make_ret('timeout', 'decode_deadline_after_splice')

        return make_ret('ok', f'fmt={fmt_n} flags={flags:#x} lvl={lvl}')
    finally:
        for tp in temps:
            if os.path.exists(tp):
                try:
                    os.remove(tp)
                except OSError:
                    pass
