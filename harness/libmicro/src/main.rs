use std::env;
use std::ffi::c_void;
use std::fs;
use std::time::Instant;

// Direct FFI to pinned libzstd 1.6.0 static library (zero external crates).
#[repr(C)]
struct ZstdCCtx {
    _private: [u8; 0],
}
#[repr(C)]
struct ZstdDCtx {
    _private: [u8; 0],
}

// zstd.h constants (verified against zstd 1.6.0 zstd.h)
const ZSTD_C_COMPRESSION_LEVEL: i32 = 100;
const ZSTD_C_CHECKSUM_FLAG: i32 = 201;
const ZSTD_C_NB_WORKERS: i32 = 400;
const ZSTD_RESET_SESSION_ONLY: i32 = 1;

unsafe extern "C" {
    fn ZSTD_versionNumber() -> u32;
    fn ZSTD_isError(code: usize) -> u32;
    fn ZSTD_compressBound(src_size: usize) -> usize;
    fn ZSTD_createCCtx() -> *mut ZstdCCtx;
    fn ZSTD_freeCCtx(cctx: *mut ZstdCCtx) -> usize;
    fn ZSTD_CCtx_reset(cctx: *mut ZstdCCtx, reset: i32) -> usize;
    fn ZSTD_CCtx_setParameter(cctx: *mut ZstdCCtx, param: i32, value: i32) -> usize;
    fn ZSTD_CCtx_refPrefix(cctx: *mut ZstdCCtx, prefix: *const c_void, prefix_size: usize) -> usize;
    fn ZSTD_compress2(
        cctx: *mut ZstdCCtx,
        dst: *mut c_void,
        dst_capacity: usize,
        src: *const c_void,
        src_size: usize,
    ) -> usize;
    fn ZSTD_createDCtx() -> *mut ZstdDCtx;
    fn ZSTD_freeDCtx(dctx: *mut ZstdDCtx) -> usize;
    fn ZSTD_DCtx_reset(dctx: *mut ZstdDCtx, reset: i32) -> usize;
    fn ZSTD_DCtx_refPrefix(dctx: *mut ZstdDCtx, prefix: *const c_void, prefix_size: usize) -> usize;
    fn ZSTD_decompressDCtx(
        dctx: *mut ZstdDCtx,
        dst: *mut c_void,
        dst_capacity: usize,
        src: *const c_void,
        src_size: usize,
    ) -> usize;
}

fn median_ns(mut v: Vec<u128>) -> u128 {
    v.sort_unstable();
    let n = v.len();
    if n % 2 == 1 {
        v[n / 2]
    } else {
        (v[n / 2 - 1] + v[n / 2]) / 2
    }
}

fn bench_loop<F: FnMut() -> u128>(
    min_iters: usize,
    max_iters: usize,
    target_ns: u128,
    mut f: F,
) -> (u128, usize) {
    // 1 warmup + verify (verify happens inside f() after elapsed() is recorded)
    let _ = f();
    let mut times = Vec::with_capacity(min_iters.max(16));
    let mut total = 0u128;
    for i in 0..max_iters {
        let dt = f();
        times.push(dt);
        total += dt;
        if i + 1 >= min_iters && total >= target_ns {
            break;
        }
    }
    let n_iters = times.len();
    (median_ns(times), n_iters)
}

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            _ => out.push(ch),
        }
    }
    out
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!("Usage: libmicro PAIRS.tsv");
        std::process::exit(2);
    }
    let zstd_ver = unsafe { ZSTD_versionNumber() };
    let list_text = fs::read_to_string(&args[1]).expect("read pairs tsv");

    let cctx = unsafe { ZSTD_createCCtx() };
    let dctx = unsafe { ZSTD_createDCtx() };
    assert!(!cctx.is_null() && !dctx.is_null());

    let nd_levels: &[u8] = &[0, 1, 3, 5];
    let zs_levels: &[i32] = &[3, 9, 19];

    for line in list_text.lines() {
        if line.trim().is_empty() || line.starts_with('#') {
            continue;
        }
        let parts: Vec<&str> = line.split('\t').collect();
        if parts.len() < 4 {
            continue;
        }
        let (pair_id, category, base_p, new_p) = (parts[0], parts[1], parts[2], parts[3]);
        let base = fs::read(base_p).expect("read base");
        let new = fs::read(new_p).expect("read new");

        // --- ndelta library (1 thread, --check ON to match zstd checksumFlag=1) ---
        let mut nd_enc = ndelta::Encoder::new();
        let mut nd_dec = ndelta::Decoder::new();
        let dec_opts = ndelta::DecodeOptions::new().threads(1);

        for &lvl in nd_levels {
            let opts = ndelta::Options::level(lvl).threads(1).check(true);
            let mut delta = Vec::new();
            let mut out = Vec::new();

            let (enc_ns, enc_iters) = bench_loop(5, 200, 60_000_000, || {
                delta.clear();
                let t0 = Instant::now();
                nd_enc
                    .encode_into(base.as_slice(), &new, opts, &mut delta)
                    .expect("ndelta encode");
                t0.elapsed().as_nanos()
            });
            let (dec_ns, dec_iters) = bench_loop(5, 200, 60_000_000, || {
                out.clear();
                let t0 = Instant::now();
                nd_dec
                    .decode_into(base.as_slice(), &delta, dec_opts, &mut out)
                    .expect("ndelta decode");
                let dt = t0.elapsed().as_nanos();
                assert_eq!(out, new, "ndelta mismatch on {pair_id} lvl {lvl}");
                dt
            });
            println!(
                "{{\"pair_id\":\"{}\",\"category\":\"{}\",\"base_bytes\":{},\"new_bytes\":{},\"tool\":\"ndelta-lib\",\"preset\":\"-{}\",\"checksum\":true,\"delta_bytes\":{},\"enc_ns\":{},\"dec_ns\":{},\"enc_iters\":{},\"dec_iters\":{},\"zstd_ver\":{}}}",
                json_escape(pair_id),
                json_escape(category),
                base.len(),
                new.len(),
                lvl,
                delta.len(),
                enc_ns,
                dec_ns,
                enc_iters,
                dec_iters,
                zstd_ver
            );
        }

        // --- libzstd ZSTD_CCtx_refPrefix (reattached EVERY iteration, checksumFlag=1, nbWorkers=0) ---
        let cap = unsafe { ZSTD_compressBound(new.len()) } + 64;
        let mut zbuf = vec![0u8; cap];
        let mut zout = vec![0u8; new.len().max(1)];

        for &lvl in zs_levels {
            let mut dlen = 0usize;
            let (enc_ns, enc_iters) = bench_loop(5, 200, 60_000_000, || unsafe {
                let t0 = Instant::now();
                let rc = ZSTD_CCtx_reset(cctx, ZSTD_RESET_SESSION_ONLY);
                assert_eq!(ZSTD_isError(rc), 0);
                assert_eq!(ZSTD_isError(ZSTD_CCtx_setParameter(cctx, ZSTD_C_COMPRESSION_LEVEL, lvl)), 0);
                assert_eq!(ZSTD_isError(ZSTD_CCtx_setParameter(cctx, ZSTD_C_CHECKSUM_FLAG, 1)), 0);
                assert_eq!(ZSTD_isError(ZSTD_CCtx_setParameter(cctx, ZSTD_C_NB_WORKERS, 0)), 0);
                assert_eq!(
                    ZSTD_isError(ZSTD_CCtx_refPrefix(cctx, base.as_ptr().cast(), base.len())),
                    0
                );
                let n = ZSTD_compress2(
                    cctx,
                    zbuf.as_mut_ptr().cast(),
                    zbuf.len(),
                    new.as_ptr().cast(),
                    new.len(),
                );
                assert_eq!(ZSTD_isError(n), 0, "zstd compress error");
                let dt = t0.elapsed().as_nanos();
                dlen = n;
                dt
            });

            let (dec_ns, dec_iters) = bench_loop(5, 200, 60_000_000, || unsafe {
                let t0 = Instant::now();
                let rc = ZSTD_DCtx_reset(dctx, ZSTD_RESET_SESSION_ONLY);
                assert_eq!(ZSTD_isError(rc), 0);
                assert_eq!(
                    ZSTD_isError(ZSTD_DCtx_refPrefix(dctx, base.as_ptr().cast(), base.len())),
                    0
                );
                let n = ZSTD_decompressDCtx(
                    dctx,
                    zout.as_mut_ptr().cast(),
                    zout.len(),
                    zbuf.as_ptr().cast(),
                    dlen,
                );
                assert_eq!(ZSTD_isError(n), 0, "zstd decompress error");
                let dt = t0.elapsed().as_nanos();
                assert_eq!(&zout[..n], new.as_slice(), "libzstd mismatch on {pair_id} lvl {lvl}");
                dt
            });
            println!(
                "{{\"pair_id\":\"{}\",\"category\":\"{}\",\"base_bytes\":{},\"new_bytes\":{},\"tool\":\"libzstd\",\"preset\":\"-{}\",\"checksum\":true,\"delta_bytes\":{},\"enc_ns\":{},\"dec_ns\":{},\"enc_iters\":{},\"dec_iters\":{},\"zstd_ver\":{}}}",
                json_escape(pair_id),
                json_escape(category),
                base.len(),
                new.len(),
                lvl,
                dlen,
                enc_ns,
                dec_ns,
                enc_iters,
                dec_iters,
                zstd_ver
            );
        }
    }

    unsafe {
        ZSTD_freeCCtx(cctx);
        ZSTD_freeDCtx(dctx);
    }
}
