# Benchmark harness

Code used to run the benchmark, included for inspection and reuse. It hard-codes core assignments and paths for the test laptop, so running it on another machine requires edits. Private paths and some comments were removed; the logic is unchanged.

| File | Role |
|---|---|
| `toolmatrix.py` | tools, presets, and exact command lines |
| `run_bench.py` | job runner and measurement logging |
| `launcher.c` | process launcher and timer |
| `recompress_v2.py` | "unpack, diff, repack" implementation |
| `calibrate.py` | speed check run before and after the benchmark |
| `fetch.py` | downloads test files from the manifests; works on any machine |
| `make_tier4.py` | generates the edge-case files |
| `libmicro/` | library-level timing for ndelta and zstd |
| `tools.tsv` | tool versions, build flags, and checksums |
