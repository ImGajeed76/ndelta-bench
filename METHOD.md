# Method

## Machine and environment

HP ZBook Ultra G1a with an AMD Ryzen AI MAX+ PRO 395 (16 cores) and 128 GB of RAM, running Bazzite with Linux 7.3.8.

- The CPU clock was fixed at 2.8 GHz, with boost and hyper-threading turned off.
- All input and output files stayed in RAM so disk speed did not affect the numbers.
- The desktop and background system processes ran on two separate cores.

## Test files

All files were collected after the tested version of ndelta was finished, so ndelta was never tuned on them. Each file is listed in [files/](files) with its source URL and SHA-256 checksum. Text groups pair consecutive versions plus one oldest-to-newest pair. Program groups take two or three pairs across three releases.

Some archives, such as tarballs compressed with zstd, were built from downloaded inputs and carry `constructed` as their origin in the file lists. The `tier4-stress` group contains small generated files for edge cases (empty, identical, or unrelated files); those rows are in the raw data but excluded from the results.

Downloading a file group:

```bash
python3 harness/fetch.py corpus files/fresh-source.json
```

The script does not build constructed files and reports them as failed.

## Tools and commands

| Tool | Version |
|---|---|
| ndelta | 0.1.0, commit `b58a7246` |
| zstd | 1.6.0 |
| hdiffz and hpatchz | 5.1.3 |
| xdelta3 | 3.2.2 |
| brotli | 1.2.1 |
| bsdiff | 4.3 with the Debian patches |
| zucchini | Mozilla build of 2026-11-23, patches packed with xz |
| xz | 5.8.4 |

Checksums and build flags are in [harness/tools.tsv](harness/tools.tsv). None of the tools were compiled for this specific processor.

Commands below are for 1 core. For 8-core runs, `--threads 8`, `-T8`, and `-p-8` replace the single-core thread options.

| Name | Make | Apply |
|---|---|---|
| ndelta -0 to -6 | `ndelta encode -3 --check --threads 1 OLD NEW -o PATCH` | `ndelta decode --threads 1 OLD PATCH -o OUT` |
| ndelta -3 --no-containers | `ndelta encode -3 --no-containers --check --threads 1 OLD NEW -o PATCH` | same |
| ndelta -5 --zstd-high | `ndelta encode -5 --zstd-high --check --threads 1 OLD NEW -o PATCH` | same |
| zstd -3, -9, -19 | `zstd -q -f --single-thread -19 --patch-from=OLD NEW -o PATCH` | `zstd -d -q -f --patch-from=OLD PATCH -o OUT` |
| zstd -22 | `zstd -q -f --single-thread --ultra -22 --patch-from=OLD NEW -o PATCH` | same |
| hdiffz fast | `hdiffz -f -d -s-64 -SD -c-zstd-3 -p-1 OLD NEW PATCH` | `hpatchz -f -p-1 OLD PATCH OUT` |
| hdiffz default | `hdiffz -f -d -c-zstd -p-1 OLD NEW PATCH` | same |
| hdiffz max | `hdiffz -f -d -m -SD -c-zstd-21-24 -p-1 OLD NEW PATCH` | same |
| hdiffz window | `hdiffz -f -d -m -WD -w-64m-256k -c-zstd-21-24 -p-1 OLD NEW PATCH` | same |
| xdelta3 fast | `xdelta3 -e -f -1 -S none -a -A= -D -R -B SIZE -s OLD NEW PATCH` | `xdelta3 -d -f -D -R -B SIZE -s OLD PATCH OUT` |
| xdelta3 default | `xdelta3 -e -f -a -A= -D -R -B SIZE -s OLD NEW PATCH` | same |
| xdelta3 max | `xdelta3 -e -f -9 -S lzma -a -A= -D -R -B SIZE -s OLD NEW PATCH` | same |
| brotli -q5, -q9, -q11 | `brotli -q 11 --large_window=30 -f -D OLD -o PATCH NEW` | `brotli -d --large_window=30 -f -D OLD -o OUT PATCH` |
| bsdiff | `bsdiff OLD NEW PATCH` | `bspatch OLD OUT PATCH` |
| whole file, zstd | `zstd -q -f --single-thread -19 NEW -o PATCH` | `zstd -d -q -f PATCH -o OUT` |
| whole file, xz | `xz -T1 -9e -c NEW > PATCH` | `xz -T1 -d -c PATCH > OUT` |

- `--check` makes ndelta add a 5-byte checksum that is verified when applying the patch. It is on because `zstd` also verifies its output by default. `brotli` and all `hdiffz` settings except window have no such check.
- `zstd` adds `--long=31` when `OLD` and `NEW` together exceed 128 MB.
- `SIZE` for `xdelta3` is the old file's size rounded up to a power of two, at least 1 MB.
- "Unpack, diff, repack" unpacks both archives, creates a zstd patch of the contents, and packs the result back into an archive. The implementation is in [harness/recompress_v2.py](harness/recompress_v2.py).

## Running and timing

A job is one file pair, one tool, and one setting. Every job ran on 1 core; tools that support multithreading also ran on 8 cores. Within each file group, jobs across all tools ran in random order so a temporary slowdown could not hit only one tool.

- Jobs faster than 0.2 seconds ran 5 times, jobs under 10 seconds ran 3 times, and longer jobs ran once. Reported times and memory use the median.
- If the CPU clock drifted by more than 1% during a run, the job ran once more and the second run counted.
- Wall time covers the entire command, including process startup and writing the output file.
- Every decoded output was checked against the target file by SHA-256.
- A 1-core job and an 8-core job could run at the same time on separate halves of the processor. A prior check showed this changed median times by less than 1% and slowed any single job by at most 3.2%.

## Files a tool cannot handle

`brotli` cannot use an old file larger than 48 MB, `zucchini` only applies to executables and Android apps, and "unpack, diff, repack" cannot reconstruct every archive. When a tool skips or fails on a file, the new file is counted as packed standalone with `zstd -19`, plus the time spent on the failed attempt. Tables in [RESULTS.md](RESULTS.md) show how many files each tool handled directly.

## Sending updates

The transfer grids in [RESULTS.md](RESULTS.md#sending-updates) are calculated, not measured on a network. For a single update, the total time is making the patch, sending it, and applying it. For many downloads, it is sending and applying, assuming the patch was made once beforehand. Sending time is patch size divided by link speed, with no network latency or protocol overhead.

## Timing repeatability

Speed checks before and after the main run disagreed by up to 14% on some jobs. To measure the drift, 4,764 random jobs and five histories were timed again the next day.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/repeat-dark.svg">
  <img src="charts/repeat-light.svg" alt="Second timing compared with the first">
</picture>

- Making patches took about the same time on both days. Applying patches was about 3% faster on the second day, and up to 10% faster for individual settings on programs.
- The change was not equal across tools. For applying patches to programs on 1 core, `hdiffz` and `zstd` gained about 5%, while `ndelta` gained 2%.
- On programs, nearly all of the difference was time spent in the Linux kernel rather than in the tools themselves. The cause is unknown.
- All patches were identical.

Because of this variation, timing differences below 10% count as ties. Reported results use the first run; the repeat run is in `data/second-timing.csv.zst`.
