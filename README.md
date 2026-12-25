# ndelta benchmark

Benchmarks for [ndelta](https://github.com/ImGajeed76/ndelta), a delta compression algorithm, compared with zstd, hdiffz, xdelta3, brotli, bsdiff, and zucchini. All of them encode a new version of a file as a patch against an older version.

The dataset covers 1,256 pairs of real files across 10 file types and 50 multi-version histories, with about 1.1 million measurements in total. Every patch was applied and checked byte for byte against the target file.

This benchmark comes from the author of ndelta. All raw data, file lists, commands, and scripts are in this repository so every number can be checked. Several [limits and flaws](#limits-and-flaws) affect how broadly the numbers apply.

## Size, speed, and memory

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/overview-dark.svg">
  <img src="charts/overview-light.svg" alt="Patch size against the time to make and to apply the patch">
</picture>

Across all 10 file types, higher ndelta levels reduce patch size at the cost of longer time to make and apply patches, and higher memory use.

Per-type charts, full tables with 1-core and 8-core timings and memory, and a calculated comparison of [sending updates](RESULTS.md#sending-updates) over different link speeds are in [RESULTS.md](RESULTS.md).

## By file type

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/by-kind-dark.svg">
  <img src="charts/by-kind-light.svg" alt="Patch size of ndelta compared with the best other tool, by kind of file">
</picture>

## Long histories

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/histories-dark.svg">
  <img src="charts/histories-light.svg" alt="Average patch size in long histories">
</picture>

ndelta can reference up to 16 older versions for a single patch; the other tools received the same 16 versions joined into one file. On the 45 text histories (30 versions each), referencing 16 versions shrinks `ndelta -5` patches by 8% compared with using only the previous version, and leaves them 24% smaller than `brotli -q11`. The 5 binary and archive histories used only the previous version, and 4 of those 5 files are Go programs or JAR archives.

## Limits and flaws

These points came up during the benchmark or after it. The results are valid for what was measured, though several parts could be fairer.

- Too many Go programs. Every Windows and ARM executable in the dataset is written in Go, along with half of the Linux ones (10 of 20). The program groups therefore say little about binaries from other compilers. On the 10 Linux programs written in C and C++, `ndelta -3` patches are 9% smaller than the best other tool, while `ndelta -1` patches are 34% larger.
- No other tool unpacks ZIP files. Delta tools that unpack ZIP containers exist, but none were tested. The apps and ZIP result shows the effect of unpacking, not how ndelta compares with other ZIP-aware tools. With unpacking disabled (`--no-containers`), ndelta patches are the same size as those of `hdiffz`.
- Timing variation. When 4,764 jobs were measured again the next day, most times shifted by less than 10%. Differences under 10% count as ties. Patch sizes were identical across both runs.
- 35 ndelta jobs ran again. A thread-count limit in the benchmark rejected the results of 35 multi-core ndelta jobs; no other tool reached it. Those jobs were re-run without the limit, and the rejected runs remain in the raw data.
- One laptop at 2.8 GHz. Everything ran on a single machine with a fixed clock. Timings differ on other hardware.
- No large files. The largest file in the dataset is 79 MB.

A newer run with more C, C++, and Rust binaries and another ZIP-unpacking tool makes sense at some point. The file lists, commands, and benchmark code in this repository are open for anyone who wants to repeat or extend the test.

## Repository layout

| Path | Contents |
|---|---|
| [RESULTS.md](RESULTS.md) | charts and tables for every file type, histories, and transfer estimates |
| [METHOD.md](METHOD.md) | hardware, tool versions, exact commands, and timing checks |
| [data/](data) | raw measurement tables |
| [files/](files) | file lists with source URLs and SHA-256 checksums |
| [harness/](harness) | scripts and launcher used to run the benchmark |
| [report/](report) | scripts that generate the tables and charts |

Rebuilding all tables and charts from the raw data:

```bash
python3 report/make_report.py
```

## License

MIT, see [LICENSE](LICENSE). The test files belong to their respective owners and are only referenced by URL and checksum.
