#!/usr/bin/env python3
"""Deterministically generate Tier 4 (Stress, Edge-Case & Micro-Benchmark) corpus and manifest.

Seeded with 20261223 (SHA-256 deterministic byte generator) so anyone can reproduce exact byte-for-byte
inputs without external downloads. It covers:
  1. CLI startup floor (1-byte identical + 1-byte edit) & tiny files (10 pairs: 64 B - 4 KiB)
     + 0-byte empty-file transitions (0->N and N->0)
  2. Identical files & 1-byte edits (5 pairs across 1 KiB - 50 MiB)
  3. Unrelated / CSPRNG random / incompressible pairs (6 pairs)
  4. Block shifts & reorders (2 pairs: 10 MiB prepend to 50 MiB; 16 x 4 MiB blocks shuffled)
  5. High-churn updates (4 pairs: 60-80% churn on structured text & synthetic binary)
  6. Integrity & --long sensitivity subset (tagged in meta)

Writes files into corpus/tier4-stress/ (also hard-linked in .store/) and writes
manifests/tier4-stress.json.
"""
import hashlib, json, os, random, struct

FB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(FB, 'corpus')
STORE = os.path.join(CORPUS, '.store')
SET_NAME = 'tier4-stress'
SET_DIR = os.path.join(CORPUS, SET_NAME)
MANIFEST_OUT = os.path.join(FB, 'manifests', f'{SET_NAME}.json')


def det_bytes(seed_str, n):
    """Deterministic high-entropy bytes using SHA-256 counter mode."""
    out = bytearray()
    ctr = 0
    base = seed_str.encode()
    while len(out) < n:
        out.extend(hashlib.sha256(base + struct.pack('<Q', ctr)).digest())
        ctr += 1
    return bytes(out[:n])


def det_structured_text(seed_int, n):
    """Deterministic realistic source/JSON-like text of length n."""
    rng = random.Random(seed_int)
    tokens = [
        b'function process_record(ctx, id, payload) {\n',
        b'  const status = validate_header(payload.magic, payload.version);\n',
        b'  if (!status.ok) return { error: "invalid_frame", code: 400 };\n',
        b'  for (let i = 0; i < payload.entries.length; i++) {\n',
        b'    const entry = payload.entries[i];\n',
        b'    ctx.metrics.count += entry.bytes;\n',
        b'    emit_chunk(ctx.writer, entry.offset, entry.length, entry.digest);\n',
        b'  }\n',
        b'  return { ok: true, id: id, checksum: finalize(ctx) };\n',
        b'}\n\n',
    ]
    out = bytearray()
    line_no = 0
    while len(out) < n:
        if rng.random() < 0.18:
            out.extend(f'// block {line_no:06d} tag={rng.randint(1000,999999)}\n'.encode())
        out.extend(rng.choice(tokens))
        line_no += 1
    return bytes(out[:n])


def det_synthetic_binary(seed_int, n):
    """Deterministic semi-structured binary (code/table-like records + pointers)."""
    rng = random.Random(seed_int)
    out = bytearray()
    off = 0
    while len(out) < n:
        op = rng.choice((0x48, 0x89, 0x8B, 0xE8, 0xE9, 0x55, 0xC3, 0x0F))
        val = (off + rng.randint(-4096, 4096)) & 0xFFFFFFFF
        out.extend(struct.pack('<BBHI', op, rng.randint(0, 15), rng.randint(0, 65535), val))
        off += 8
    return bytes(out[:n])


def mutate_bytes(data, seed_int, frac):
    """Replace ~frac of 256-byte chunks with new deterministic content."""
    rng = random.Random(seed_int)
    buf = bytearray(data)
    step = 256
    for i in range(0, len(buf), step):
        if rng.random() < frac:
            end = min(i + step, len(buf))
            repl = det_bytes(f'mut-{seed_int}-{i}', end - i)
            buf[i:end] = repl
    return bytes(buf)


def mutate_text_churn(data, seed_int, frac):
    """Replace ~frac of lines with new deterministic lines (simulates major rewrite)."""
    rng = random.Random(seed_int)
    lines = data.splitlines(keepends=True)
    out = []
    for idx, ln in enumerate(lines):
        if rng.random() < frac:
            out.append(f'  const rewritten_{idx} = compute_v2({rng.randint(1,99999)}, "{seed_int}_{idx}");\n'.encode())
        else:
            out.append(ln)
    return b''.join(out)


def main():
    os.makedirs(STORE, exist_ok=True)
    os.makedirs(SET_DIR, exist_ok=True)
    files = {}
    cases = []

    def add_blob(data, desc):
        h = hashlib.sha256(data).hexdigest()
        sp = os.path.join(STORE, h)
        if not os.path.exists(sp):
            open(sp, 'wb').write(data)
        if h not in files:
            files[h] = {
                'sha256': h,
                'size': len(data),
                'origin': {'kind': 'generated', 'script': 'fresh-build/gen/make_tier4.py', 'seed': 20261223, 'desc': desc},
            }
        return h

    def add_pair(case_name, b_bytes, n_bytes, meta=None):
        hb = add_blob(b_bytes, f'{case_name}:base')
        hn = add_blob(n_bytes, f'{case_name}:new')
        cdir = os.path.join(SET_DIR, case_name)
        os.makedirs(cdir, exist_ok=True)
        for vname, h in (('0', hb), ('1', hn)):
            dst = os.path.join(cdir, vname)
            if os.path.exists(dst):
                os.unlink(dst)
            os.link(os.path.join(STORE, h), dst)
        open(os.path.join(cdir, 'SOURCE.toml'), 'w').write(
            f'set = "{SET_NAME}"\nsplit = "stress"\ncase = "{case_name}"\norigin = "generated (seed 20261223)"\n'
        )
        rec = {'case': case_name, 'split': 'stress', 'versions': [['0', hb], ['1', hn]]}
        if meta:
            rec['meta'] = meta
        cases.append(rec)

    # 1. CLI startup floor (1 B identical + 1 B edit)
    add_pair('startup/one-byte-identical', b'A', b'A', {'role': 'startup_floor', 'identical': True, 'sensitivity': True})
    add_pair('startup/one-byte-edit', b'A', b'B', {'role': 'startup_floor', 'sensitivity': True})

    # 2. Empty-file (0-byte) transitions
    t4k = det_structured_text(100, 4096)
    add_pair('empty/zero-to-4k', b'', t4k, {'role': 'empty_base'})
    add_pair('empty/4k-to-zero', t4k, b'', {'role': 'empty_target', 'exclude_from_geomean': True})

    # 3. Tiny files (10 pairs across 64 B - 4 KiB)
    tiny_sizes = [64, 128, 256, 512, 768, 1024, 1536, 2048, 3072, 4096]
    for i, sz in enumerate(tiny_sizes):
        b = det_structured_text(200 + i, sz)
        # small 12-byte edit in the middle
        mid = sz // 2
        n = b[:mid] + b'PATCH_TINY__'[:min(12, sz - mid)] + b[min(mid + 12, sz):]
        add_pair(f'tiny/text-{sz}b', b, n, {'role': 'tiny', 'sensitivity': (sz == 1024)})

    # 4. Identical files & 1-byte edits across 1 KiB - 50 MiB (5 pairs)
    for tag, sz, identical in [
        ('ident-1k', 1024, True),
        ('ident-1m', 1 << 20, True),
        ('edit1b-64k', 64 << 10, False),
        ('edit1b-4m', 4 << 20, False),
        ('edit1b-50m', 50 << 20, False),
    ]:
        b = det_structured_text(300 + sz, sz)
        if identical:
            n = b
        else:
            pos = sz // 2
            n = b[:pos] + bytes([b[pos] ^ 0x01]) + b[pos + 1:]
        add_pair(f'edge/{tag}', b, n, {'role': 'identical' if identical else 'one_byte_edit', 'sensitivity': (tag in ('ident-1m', 'edit1b-4m'))})

    # 5. Unrelated / random / incompressible pairs (6 pairs)
    add_pair('negative/random-1m', det_bytes('rand-a-1m', 1 << 20), det_bytes('rand-b-1m', 1 << 20), {'role': 'incompressible'})
    add_pair('negative/random-16m', det_bytes('rand-a-16m', 16 << 20), det_bytes('rand-b-16m', 16 << 20), {'role': 'incompressible', 'sensitivity': True})
    add_pair('negative/unrelated-text-1m', det_structured_text(401, 1 << 20), det_synthetic_binary(402, 1 << 20), {'role': 'unrelated'})
    add_pair('negative/unrelated-bin-8m', det_synthetic_binary(403, 8 << 20), det_structured_text(404, 8 << 20), {'role': 'unrelated'})
    # Two high-entropy pseudo-media (different random compressed streams with JPEG/MP4-like headers)
    add_pair('negative/incomp-jpeg-like-2m', b'\xff\xd8\xff\xe0' + det_bytes('jpg-a', (2 << 20) - 4), b'\xff\xd8\xff\xe0' + det_bytes('jpg-b', (2 << 20) - 4), {'role': 'incompressible_media'})
    add_pair('negative/incomp-mp4-like-12m', b'\x00\x00\x00\x18ftypmp42' + det_bytes('mp4-a', (12 << 20) - 12), b'\x00\x00\x00\x18ftypmp42' + det_bytes('mp4-b', (12 << 20) - 12), {'role': 'incompressible_media'})

    # 6. Block shifts & reorders (2 pairs)
    # Mild: 10 MiB prepended to a 50 MiB file
    base50 = det_structured_text(500, 50 << 20)
    pre10 = det_structured_text(501, 10 << 20)
    add_pair('shift/prepend-10m-to-50m', base50, pre10 + base50, {'role': 'block_shift'})
    # Heavy: 16 x 4 MiB blocks shuffled (64 MiB total)
    blocks = [det_synthetic_binary(600 + i, 4 << 20) for i in range(16)]
    perm = list(range(16))
    random.Random(20261223).shuffle(perm)
    add_pair('shift/shuffle-16x4m', b''.join(blocks), b''.join(blocks[i] for i in perm), {'role': 'block_reorder'})

    # 7. High-churn updates (4 pairs: 60-80% changed bytes)
    t2m = det_structured_text(700, 2 << 20)
    add_pair('churn/text-60pct-2m', t2m, mutate_text_churn(t2m, 701, 0.60), {'role': 'high_churn'})
    add_pair('churn/text-80pct-2m', t2m, mutate_text_churn(t2m, 702, 0.80), {'role': 'high_churn'})
    b8m = det_synthetic_binary(703, 8 << 20)
    add_pair('churn/bin-65pct-8m', b8m, mutate_bytes(b8m, 704, 0.65), {'role': 'high_churn'})
    add_pair('churn/bin-80pct-8m', b8m, mutate_bytes(b8m, 705, 0.80), {'role': 'high_churn'})

    manifest = {
        'format': 1,
        'set': SET_NAME,
        'split': 'stress',
        'layout': 'pairs',
        'about': 'Deterministic Tier 4 stress, edge-case, negative, shift, and sensitivity micro-suite (seed 20261223).',
        'files': files,
        'cases': cases,
    }
    open(MANIFEST_OUT, 'w').write(json.dumps(manifest, indent=2) + '\n')
    open(os.path.join(SET_DIR, 'SET.json'), 'w').write(json.dumps({
        'set': SET_NAME, 'split': 'stress', 'layout': 'pairs', 'about': manifest['about']
    }, indent=2) + '\n')
    tot_mb = sum(f['size'] for f in files.values()) / 1e6
    print(f'Generated {SET_NAME}: {len(cases)} pairs, {len(files)} unique blobs, {tot_mb:.1f} MB -> {MANIFEST_OUT}')


if __name__ == '__main__':
    main()
