// Needs libzstd.a of zstd 1.6.0: ZSTD_LIB_DIR=/path/to/zstd/lib cargo build --release
fn main() {
    println!("cargo:rerun-if-env-changed=ZSTD_LIB_DIR");
    let dir = std::env::var("ZSTD_LIB_DIR").expect("set ZSTD_LIB_DIR to the folder with libzstd.a");
    println!("cargo:rustc-link-search=native={dir}");
    println!("cargo:rustc-link-lib=static=zstd");
}
