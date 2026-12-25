# Results

Generated from [`data/main.csv.zst`](data) with `python3 report/make_report.py`. See [README.md](README.md#limits-and-flaws) for limits and flaws.

Patch size is total patch bytes divided by total new-file bytes. Times and average patch sizes are per-file averages; memory is the median across files. Timing differences under 10% count as ties; see [METHOD.md](METHOD.md#timing-repeatability).

A count such as "(48 of 60)" means the tool handled 48 of the 60 files directly. Remaining files count as the new file packed standalone with zstd -19 so totals stay comparable.

Contents: [all file types](#all-file-types), [source code](#source-code), [documents](#documents), [data files](#data-files), [Linux programs](#linux-programs), [Windows programs (Go)](#windows-programs-go), [ARM programs (Go)](#arm-programs-go), [PDFs, fonts, images](#pdfs-fonts-images), [apps and zip files](#apps-and-zip-files), [zstd packages](#zstd-packages), [Debian packages and tarballs](#debian-packages-and-tarballs), [long histories](#long-histories), [sending updates](#sending-updates)

## All file types

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/overview-dark.svg">
  <img src="charts/overview-light.svg" alt="Patch size against time for all file types">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/by-kind-dark.svg">
  <img src="charts/by-kind-light.svg" alt="Patch size compared with the best other tool">
</picture>

## Source code

80 files from 40 GitHub projects, 5 versions each. 320 patches; average new file size is 464 KB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/source-dark.svg">
  <img src="charts/source-light.svg" alt="Source code: patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 2.65% | 12.3 KB | 671 ms | 360 ms | 11 ms | 12 ms | 36.5 MB | 7.67 MB |
| **ndelta -5** | 2.72% | 12.6 KB | 251 ms | 144 ms | 5.2 ms | 5.5 ms | 16.6 MB | 4.5 MB |
| **ndelta -4** | 2.80% | 13 KB | 148 ms | 143 ms | 2.4 ms | 2.6 ms | 19.7 MB | 2.56 MB |
| **ndelta -3** | 3.18% | 14.8 KB | 65 ms | 36 ms | 1.6 ms | 1.8 ms | 8.44 MB | 2.38 MB |
| brotli -q11 | 3.20% | 14.9 KB | 274 ms | same | 0.92 ms | same | 13.7 MB | 1.9 MB |
| zstd -22 | 3.31% | 15.4 KB | 189 ms | 212 ms | 1 ms | 1.2 ms | 19.6 MB | 2.28 MB |
| **ndelta -2** | 3.32% | 15.4 KB | 63 ms | 34 ms | 1.2 ms | 1.4 ms | 8.19 MB | 2.24 MB |
| zstd -19 | 3.33% | 15.5 KB | 118 ms | 141 ms | 1 ms | 1.3 ms | 19.6 MB | 2.28 MB |
| brotli -q9 | 3.73% | 17.3 KB | 20 ms | same | 0.89 ms | same | 33.7 MB | 1.9 MB |
| brotli -q5 | 3.96% | 18.4 KB | 10 ms | same | 0.87 ms | same | 4.72 MB | 1.9 MB |
| zstd -9 | 4.06% | 18.9 KB | 6.1 ms | 7.8 ms | 0.95 ms | 1.1 ms | 12.9 MB | 2.28 MB |
| hdiffz default | 4.08% | 18.9 KB | 51 ms | 48 ms | 0.85 ms | 1.1 ms | 4.14 MB | 1.98 MB |
| hdiffz max | 4.12% | 19.1 KB | 53 ms | 50 ms | 0.8 ms | 1 ms | 4.29 MB | 1.98 MB |
| **ndelta -1** | 4.28% | 19.9 KB | 8.9 ms | 8.3 ms | 1.2 ms | 1.4 ms | 5.42 MB | 2.11 MB |
| xdelta3 max | 4.59% | 21.3 KB | 31 ms | same | 1.9 ms | same | 9.86 MB | 1.87 MB |
| zstd -3 | 4.97% | 23.1 KB | 2.2 ms | 2.7 ms | 0.97 ms | 1.1 ms | 3.07 MB | 2.28 MB |
| hdiffz fast | 5.39% | 25 KB | 3.2 ms | 3.3 ms | 0.77 ms | 0.93 ms | 2.74 MB | 1.98 MB |
| xdelta3 default | 5.55% | 25.8 KB | 10 ms | same | 2.1 ms | same | 8.42 MB | 1.87 MB |
| bsdiff | 5.78% | 26.8 KB | 81 ms | same | 5.4 ms | same | 3.44 MB | 1.79 MB |
| **ndelta -0** | 6.04% | 28 KB | 6 ms | 5.8 ms | 0.75 ms | 0.87 ms | 4.32 MB | 1.99 MB |
| xdelta3 fast | 8.78% | 40.7 KB | 3.8 ms | same | 1.1 ms | same | 5.39 MB | 1.59 MB |
| whole file, xz -9e | 11.06% | 51.3 KB | 161 ms | same | 2.6 ms | same | 35.7 MB | 1.34 MB |
| whole file, zstd -19 | 11.39% | 52.9 KB | 155 ms | 150 ms | 1 ms | 1.2 ms | 11.1 MB | 2.02 MB |
| whole file, zstd -3 | 15.44% | 71.6 KB | 1.9 ms | 2.2 ms | 1 ms | 1.1 ms | 2.81 MB | 2.02 MB |

</details>

## Documents

64 documentation files from 32 GitHub projects and 16 Wikipedia articles in different scripts, 5 versions each. 320 patches; average new file size is 220 KB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/doc-dark.svg">
  <img src="charts/doc-light.svg" alt="Documents: patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 2.81% | 6.18 KB | 258 ms | 154 ms | 6.4 ms | 6.7 ms | 25.4 MB | 5.19 MB |
| **ndelta -5** | 2.91% | 6.41 KB | 99 ms | 62 ms | 3.2 ms | 3.4 ms | 8.61 MB | 3.17 MB |
| **ndelta -4** | 3.00% | 6.61 KB | 63 ms | 63 ms | 1.5 ms | 1.6 ms | 7.53 MB | 2.11 MB |
| **ndelta -3** | 3.36% | 7.41 KB | 27 ms | 18 ms | 1 ms | 1.2 ms | 5.66 MB | 1.98 MB |
| brotli -q11 | 3.41% | 7.5 KB | 109 ms | same | 0.56 ms | same | 7.39 MB | 1.25 MB |
| **ndelta -2** | 3.49% | 7.68 KB | 26 ms | 17 ms | 0.85 ms | 0.98 ms | 5.38 MB | 1.85 MB |
| zstd -22 | 3.51% | 7.72 KB | 70 ms | 79 ms | 0.69 ms | 0.89 ms | 6.48 MB | 1.75 MB |
| zstd -19 | 3.51% | 7.73 KB | 47 ms | 57 ms | 0.69 ms | 0.89 ms | 6.48 MB | 1.75 MB |
| brotli -q9 | 3.78% | 8.33 KB | 12 ms | same | 0.55 ms | same | 29.7 MB | 1.25 MB |
| brotli -q5 | 3.99% | 8.79 KB | 5 ms | same | 0.52 ms | same | 3.83 MB | 1.25 MB |
| zstd -9 | 4.13% | 9.1 KB | 3 ms | 3.9 ms | 0.66 ms | 0.8 ms | 4.38 MB | 1.75 MB |
| **ndelta -1** | 4.17% | 9.17 KB | 4.3 ms | 4.2 ms | 0.82 ms | 0.92 ms | 3.56 MB | 1.72 MB |
| hdiffz default | 4.34% | 9.55 KB | 19 ms | 18 ms | 0.52 ms | 0.67 ms | 3.23 MB | 1.45 MB |
| hdiffz max | 4.39% | 9.67 KB | 19 ms | 19 ms | 0.49 ms | 0.68 ms | 3.29 MB | 1.45 MB |
| xdelta3 max | 4.63% | 10.2 KB | 13 ms | same | 0.98 ms | same | 6.06 MB | 1.47 MB |
| zstd -3 | 4.97% | 10.9 KB | 1.2 ms | 1.5 ms | 0.67 ms | 0.79 ms | 2.15 MB | 1.75 MB |
| xdelta3 default | 5.27% | 11.6 KB | 4.9 ms | same | 1 ms | same | 5.67 MB | 1.47 MB |
| bsdiff | 5.32% | 11.7 KB | 35 ms | same | 2.4 ms | same | 1.8 MB | 1.26 MB |
| **ndelta -0** | 5.62% | 12.4 KB | 2.9 ms | 2.9 ms | 0.51 ms | 0.61 ms | 2.51 MB | 1.59 MB |
| hdiffz fast | 5.65% | 12.4 KB | 1.6 ms | 1.7 ms | 0.47 ms | 0.64 ms | 2.58 MB | 1.45 MB |
| xdelta3 fast | 8.35% | 18.4 KB | 2 ms | same | 0.58 ms | same | 3.3 MB | 1.2 MB |
| whole file, xz -9e | 17.25% | 38 KB | 76 ms | same | 1.8 ms | same | 28.5 MB | 1.07 MB |
| whole file, zstd -19 | 17.77% | 39.1 KB | 70 ms | 69 ms | 0.72 ms | 0.93 ms | 3.85 MB | 1.62 MB |
| whole file, zstd -3 | 22.12% | 48.7 KB | 1.3 ms | 1.5 ms | 0.7 ms | 0.82 ms | 2.02 MB | 1.62 MB |

</details>

## Data files

80 JSON, CSV, YAML, XML and similar files from 40 GitHub projects, 5 versions each. 320 patches; average new file size is 676 KB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/data-dark.svg">
  <img src="charts/data-light.svg" alt="Data files: patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 1.59% | 10.7 KB | 570 ms | 362 ms | 6.8 ms | 7.2 ms | 34.4 MB | 4.54 MB |
| **ndelta -5** | 1.62% | 10.9 KB | 185 ms | 131 ms | 4 ms | 4.3 ms | 15.8 MB | 3.08 MB |
| **ndelta -4** | 1.67% | 11.3 KB | 132 ms | 130 ms | 2 ms | 2.2 ms | 14.3 MB | 2.24 MB |
| **ndelta -3** | 1.86% | 12.6 KB | 47 ms | 25 ms | 1.3 ms | 1.5 ms | 7.4 MB | 2.11 MB |
| brotli -q11 | 1.91% | 12.9 KB | 274 ms | same | 1 ms | same | 12.4 MB | 1.64 MB |
| **ndelta -2** | 1.93% | 13 KB | 46 ms | 23 ms | 1.1 ms | 1.3 ms | 7.33 MB | 1.98 MB |
| zstd -22 | 1.97% | 13.3 KB | 289 ms | 355 ms | 1.1 ms | 1.4 ms | 11.1 MB | 2.15 MB |
| zstd -19 | 1.99% | 13.4 KB | 151 ms | 204 ms | 1.1 ms | 1.4 ms | 11.1 MB | 2.15 MB |
| brotli -q9 | 2.19% | 14.8 KB | 21 ms | same | 0.97 ms | same | 34.4 MB | 1.64 MB |
| brotli -q5 | 2.29% | 15.5 KB | 13 ms | same | 0.97 ms | same | 4.43 MB | 1.64 MB |
| **ndelta -1** | 2.36% | 15.9 KB | 6.7 ms | 6 ms | 1.1 ms | 1.2 ms | 4.66 MB | 1.86 MB |
| zstd -9 | 2.40% | 16.2 KB | 6.3 ms | 9.1 ms | 1.1 ms | 1.3 ms | 7.52 MB | 2.15 MB |
| hdiffz default | 2.49% | 16.8 KB | 39 ms | 37 ms | 0.93 ms | 1.1 ms | 3.21 MB | 1.85 MB |
| hdiffz max | 2.56% | 17.3 KB | 43 ms | 40 ms | 0.9 ms | 1.1 ms | 3.54 MB | 1.85 MB |
| xdelta3 max | 2.63% | 17.7 KB | 24 ms | same | 1.9 ms | same | 8.36 MB | 1.74 MB |
| zstd -3 | 2.87% | 19.4 KB | 2.6 ms | 3.3 ms | 1.1 ms | 1.2 ms | 2.94 MB | 2.15 MB |
| bsdiff | 2.92% | 19.7 KB | 117 ms | same | 5.6 ms | same | 2.88 MB | 1.52 MB |
| xdelta3 default | 2.97% | 20.1 KB | 8.4 ms | same | 1.9 ms | same | 7.18 MB | 1.74 MB |
| hdiffz fast | 3.05% | 20.6 KB | 5.1 ms | 5.2 ms | 0.88 ms | 1 ms | 2.6 MB | 1.85 MB |
| **ndelta -0** | 3.42% | 23.1 KB | 4.6 ms | 4.4 ms | 0.78 ms | 0.89 ms | 3.24 MB | 1.85 MB |
| xdelta3 fast | 4.73% | 32 KB | 3.8 ms | same | 1.2 ms | same | 5.2 MB | 1.46 MB |
| whole file, xz -9e | 9.27% | 62.6 KB | 289 ms | same | 3.3 ms | same | 29.8 MB | 1.2 MB |
| whole file, zstd -19 | 9.70% | 65.5 KB | 204 ms | 196 ms | 1.1 ms | 1.3 ms | 10.9 MB | 2.02 MB |
| whole file, zstd -3 | 12.83% | 86.7 KB | 2.1 ms | 2.5 ms | 1.1 ms | 1.2 ms | 2.67 MB | 2.02 MB |

</details>

## Linux programs

20 x86-64 programs and libraries, 10 in C or C++ and 10 in Go, 3 releases each. 60 patches; average new file size is 28.7 MB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/elf-x64-dark.svg">
  <img src="charts/elf-x64-light.svg" alt="Linux programs: patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 7.97% | 2.28 MB | 81 s | 32.1 s | 1.17 s | 664 ms | 1,080 MB | 52.3 MB |
| **ndelta -5** | 8.05% | 2.31 MB | 32.3 s | 13.9 s | 434 ms | 230 ms | 1,070 MB | 47 MB |
| **ndelta -4** | 8.21% | 2.35 MB | 22.9 s | 11.8 s | 335 ms | 168 ms | 1,069 MB | 47.3 MB |
| **ndelta -3** | 8.39% | 2.41 MB | 8.37 s | 1.74 s | 265 ms | 71 ms | 292 MB | 38.1 MB |
| **ndelta -2** | 9.59% | 2.75 MB | 4.98 s | 995 ms | 70 ms | 24 ms | 290 MB | 34.6 MB |
| **ndelta -1** | 10.30% | 2.95 MB | 443 ms | 130 ms | 62 ms | 24 ms | 122 MB | 36.6 MB |
| zucchini | 10.36% | 2.97 MB | 21.5 s | same | 339 ms | same | 340 MB | 66.8 MB |
| hdiffz window | 10.77% | 3.09 MB | 7.57 s | 3.91 s | 40 ms | 31 ms | 182 MB | 42.9 MB |
| hdiffz max | 10.80% | 3.1 MB | 5.46 s | 2.88 s | 43 ms | 39 ms | 191 MB | 14.6 MB |
| hdiffz default | 10.82% | 3.1 MB | 5.19 s | 2.6 s | 52 ms | 51 ms | 146 MB | 15.6 MB |
| bsdiff | 11.93% | 3.42 MB | 13 s | same | 403 ms | same | 230 MB | 60.4 MB |
| zstd -22 | 13.05% | 3.74 MB | 17.8 s | 21.1 s | 50 ms | 44 ms | 723 MB | 52.9 MB |
| zstd -19 | 14.04% | 4.02 MB | 12.5 s | 13.2 s | 50 ms | 43 ms | 152 MB | 52.9 MB |
| zstd -9 | 16.70% | 4.79 MB | 360 ms | 264 ms | 46 ms | 41 ms | 65.7 MB | 52.9 MB |
| xdelta3 max | 16.71% | 4.79 MB | 4.75 s | same | 208 ms | same | 254 MB | 47.9 MB |
| zstd -3 | 18.26% | 5.23 MB | 129 ms | 75 ms | 47 ms | 42 ms | 53.6 MB | 52.9 MB |
| xdelta3 default | 18.30% | 5.24 MB | 2.19 s | same | 228 ms | same | 154 MB | 48.3 MB |
| hdiffz fast | 20.53% | 5.89 MB | 284 ms | 129 ms | 41 ms | 37 ms | 12.8 MB | 17.8 MB |
| **ndelta -0** | 21.43% | 6.14 MB | 296 ms | 279 ms | 35 ms | 47 ms | 104 MB | 54.2 MB |
| brotli -q11 (48 of 60) | 24.65% | 7.07 MB | 34.9 s | same | 72 ms | same | 196 MB | 25 MB |
| brotli -q9 (48 of 60) | 25.41% | 7.28 MB | 7.74 s | same | 64 ms | same | 168 MB | 25.1 MB |
| brotli -q5 (48 of 60) | 25.44% | 7.29 MB | 6.28 s | same | 64 ms | same | 137 MB | 25.1 MB |
| xdelta3 fast | 27.47% | 7.88 MB | 859 ms | same | 85 ms | same | 116 MB | 46.6 MB |
| whole file, xz -9e | 31.29% | 8.97 MB | 12.7 s | same | 337 ms | same | 270 MB | 23.4 MB |
| whole file, zstd -19 | 33.46% | 9.59 MB | 9.46 s | 6.19 s | 46 ms | 37 ms | 95.1 MB | 12.7 MB |
| whole file, zstd -3 | 39.35% | 11.3 MB | 135 ms | 47 ms | 39 ms | 31 ms | 4.9 MB | 6.47 MB |

</details>

## Windows programs (Go)

12 x86-64 programs, all in Go, 3 releases each. 36 patches; average new file size is 40.1 MB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/pe-x64-dark.svg">
  <img src="charts/pe-x64-light.svg" alt="Windows programs (Go): patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 8.41% | 3.38 MB | 93.9 s | 33.4 s | 1.18 s | 441 ms | 1,394 MB | 74.2 MB |
| **ndelta -5** | 8.47% | 3.4 MB | 36.2 s | 14.8 s | 487 ms | 222 ms | 1,388 MB | 63.7 MB |
| **ndelta -4** | 8.61% | 3.46 MB | 27 s | 13 s | 385 ms | 153 ms | 1,388 MB | 60 MB |
| **ndelta -3** | 8.75% | 3.51 MB | 7.21 s | 1.38 s | 307 ms | 66 ms | 471 MB | 57.8 MB |
| **ndelta -2** | 9.46% | 3.8 MB | 5.76 s | 1.11 s | 103 ms | 32 ms | 485 MB | 55.1 MB |
| zucchini | 9.74% | 3.91 MB | 49.6 s | same | 667 ms | same | 619 MB | 106 MB |
| **ndelta -1** | 10.15% | 4.07 MB | 497 ms | 137 ms | 89 ms | 31 ms | 152 MB | 52.7 MB |
| hdiffz window | 11.17% | 4.48 MB | 11.6 s | 5.59 s | 57 ms | 43 ms | 264 MB | 61.9 MB |
| hdiffz max | 11.25% | 4.51 MB | 8.58 s | 4.43 s | 64 ms | 56 ms | 279 MB | 18.2 MB |
| hdiffz default | 11.32% | 4.54 MB | 8.12 s | 3.98 s | 76 ms | 75 ms | 182 MB | 20.4 MB |
| bsdiff | 12.25% | 4.91 MB | 19.7 s | same | 560 ms | same | 394 MB | 94.8 MB |
| zstd -22 | 14.25% | 5.72 MB | 27.1 s | 32.3 s | 73 ms | 64 ms | 761 MB | 91.6 MB |
| zstd -19 | 14.61% | 5.86 MB | 18.5 s | 20.5 s | 72 ms | 63 ms | 208 MB | 91.6 MB |
| xdelta3 max | 17.95% | 7.2 MB | 7.2 s | same | 302 ms | same | 406 MB | 65.1 MB |
| zstd -9 | 18.39% | 7.38 MB | 537 ms | 343 ms | 67 ms | 59 ms | 109 MB | 91.8 MB |
| brotli -q11 (27 of 36) | 19.42% | 7.8 MB | 56.3 s | same | 113 ms | same | 449 MB | 108 MB |
| xdelta3 default | 19.47% | 7.81 MB | 3.31 s | same | 328 ms | same | 205 MB | 66.1 MB |
| zstd -3 | 19.88% | 7.98 MB | 189 ms | 102 ms | 68 ms | 61 ms | 94.6 MB | 91.8 MB |
| brotli -q9 (27 of 36) | 20.32% | 8.15 MB | 10.7 s | same | 97 ms | same | 300 MB | 108 MB |
| brotli -q5 (27 of 36) | 20.36% | 8.17 MB | 7.42 s | same | 98 ms | same | 300 MB | 108 MB |
| hdiffz fast | 22.21% | 8.91 MB | 434 ms | 195 ms | 63 ms | 57 ms | 14.6 MB | 19.3 MB |
| **ndelta -0** | 23.47% | 9.42 MB | 400 ms | 373 ms | 49 ms | 66 ms | 137 MB | 96.4 MB |
| whole file, xz -9e | 28.31% | 11.4 MB | 17.8 s | same | 440 ms | same | 462 MB | 44.6 MB |
| xdelta3 fast | 29.10% | 11.7 MB | 1.28 s | same | 121 ms | same | 143 MB | 63.6 MB |
| whole file, zstd -19 | 30.71% | 12.3 MB | 13 s | 9.36 s | 65 ms | 53 ms | 95.1 MB | 12.8 MB |
| whole file, zstd -3 | 36.69% | 14.7 MB | 187 ms | 56 ms | 55 ms | 43 ms | 4.9 MB | 6.47 MB |

</details>

## ARM programs (Go)

10 Linux and 10 macOS programs for ARM64, all in Go, 3 releases each. 40 patches; average new file size is 38.7 MB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/arm64-dark.svg">
  <img src="charts/arm64-light.svg" alt="ARM programs (Go): patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 9.12% | 3.53 MB | 202 s | 65.7 s | 1.5 s | 855 ms | 1,365 MB | 91 MB |
| **ndelta -5** | 9.21% | 3.57 MB | 80.5 s | 29.1 s | 576 ms | 250 ms | 1,318 MB | 91 MB |
| **ndelta -4** | 9.37% | 3.63 MB | 63.4 s | 26.7 s | 478 ms | 199 ms | 1,327 MB | 90.7 MB |
| **ndelta -3** | 9.62% | 3.73 MB | 12.1 s | 2.21 s | 347 ms | 79 ms | 490 MB | 51.3 MB |
| **ndelta -2** | 11.34% | 4.39 MB | 8.29 s | 1.45 s | 111 ms | 33 ms | 499 MB | 50.5 MB |
| **ndelta -1** | 11.84% | 4.59 MB | 480 ms | 138 ms | 90 ms | 29 ms | 145 MB | 49.7 MB |
| hdiffz window | 11.89% | 4.61 MB | 11.3 s | 5.61 s | 57 ms | 42 ms | 257 MB | 54.5 MB |
| hdiffz max | 11.95% | 4.63 MB | 8.41 s | 4.5 s | 59 ms | 53 ms | 273 MB | 19.3 MB |
| hdiffz default | 12.16% | 4.71 MB | 7.87 s | 3.96 s | 71 ms | 71 ms | 175 MB | 21.4 MB |
| zucchini | 12.44% | 4.82 MB | 27.2 s | same | 423 ms | same | 503 MB | 90.7 MB |
| bsdiff | 12.74% | 4.93 MB | 19 s | same | 535 ms | same | 366 MB | 88.6 MB |
| zstd -22 | 15.41% | 5.97 MB | 24.2 s | 30.1 s | 74 ms | 66 ms | 755 MB | 85.2 MB |
| zstd -19 | 15.77% | 6.11 MB | 17.5 s | 20.4 s | 72 ms | 64 ms | 202 MB | 85.2 MB |
| brotli -q11 (36 of 40) | 16.42% | 6.36 MB | 67.3 s | same | 127 ms | same | 479 MB | 107 MB |
| brotli -q9 (36 of 40) | 17.84% | 6.91 MB | 8.95 s | same | 111 ms | same | 312 MB | 107 MB |
| brotli -q5 (36 of 40) | 17.89% | 6.93 MB | 5.03 s | same | 110 ms | same | 312 MB | 106 MB |
| xdelta3 max | 18.87% | 7.31 MB | 7 s | same | 295 ms | same | 400 MB | 58.8 MB |
| xdelta3 default | 19.99% | 7.74 MB | 3.15 s | same | 313 ms | same | 198 MB | 59 MB |
| zstd -9 | 21.38% | 8.28 MB | 537 ms | 356 ms | 67 ms | 59 ms | 103 MB | 85.6 MB |
| zstd -3 | 23.25% | 9 MB | 193 ms | 99 ms | 68 ms | 59 ms | 88.4 MB | 85.6 MB |
| hdiffz fast | 23.43% | 9.07 MB | 414 ms | 193 ms | 60 ms | 54 ms | 14 MB | 19.3 MB |
| **ndelta -0** | 25.92% | 10 MB | 361 ms | 349 ms | 48 ms | 66 ms | 130 MB | 87.5 MB |
| whole file, xz -9e | 27.48% | 10.6 MB | 16.2 s | same | 413 ms | same | 436 MB | 41.8 MB |
| xdelta3 fast | 30.57% | 11.8 MB | 1.23 s | same | 121 ms | same | 138 MB | 59.5 MB |
| whole file, zstd -19 | 30.67% | 11.9 MB | 11.9 s | 9.37 s | 64 ms | 53 ms | 95.2 MB | 12.8 MB |
| whole file, zstd -3 | 36.72% | 14.2 MB | 176 ms | 54 ms | 53 ms | 42 ms | 5.03 MB | 6.47 MB |

</details>

## PDFs, fonts, images

20 arXiv PDFs, 20 fonts and 20 Wikimedia images, 2 versions each. 60 patches; average new file size is 1.58 MB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/media-font-dark.svg">
  <img src="charts/media-font-light.svg" alt="PDFs, fonts, images: patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 65.42% | 1.03 MB | 8.85 s | 5.86 s | 645 ms | 586 ms | 104 MB | 12.7 MB |
| **ndelta -5** | 66.44% | 1.05 MB | 3.02 s | 2.1 s | 98 ms | 64 ms | 78.7 MB | 7.58 MB |
| **ndelta -4** | 66.61% | 1.05 MB | 2.02 s | 1.76 s | 78 ms | 46 ms | 62.6 MB | 6.24 MB |
| **ndelta -3** | 67.99% | 1.07 MB | 1.25 s | 544 ms | 71 ms | 35 ms | 30.7 MB | 5.82 MB |
| brotli -q11 | 75.88% | 1.2 MB | 3.21 s | same | 10 ms | same | 18.5 MB | 2.75 MB |
| zstd -22 | 76.32% | 1.21 MB | 342 ms | 419 ms | 3 ms | 2.9 ms | 37.1 MB | 2.93 MB |
| zstd -19 | 76.39% | 1.21 MB | 502 ms | 564 ms | 2.9 ms | 2.7 ms | 37 MB | 3 MB |
| brotli -q9 | 76.55% | 1.21 MB | 383 ms | same | 5.5 ms | same | 39.6 MB | 2.82 MB |
| **ndelta -2** | 76.73% | 1.21 MB | 272 ms | 173 ms | 2 ms | 1.9 ms | 21.2 MB | 2.77 MB |
| hdiffz default | 76.77% | 1.21 MB | 345 ms | 225 ms | 2.1 ms | 2.4 ms | 8.63 MB | 3.03 MB |
| hdiffz max | 76.78% | 1.21 MB | 345 ms | 231 ms | 2 ms | 2.1 ms | 8.64 MB | 2.96 MB |
| brotli -q5 | 77.00% | 1.22 MB | 92 ms | same | 5 ms | same | 7.65 MB | 2.75 MB |
| xdelta3 max | 77.05% | 1.22 MB | 346 ms | same | 7.1 ms | same | 16.1 MB | 2.98 MB |
| xdelta3 default | 77.29% | 1.22 MB | 314 ms | same | 7.1 ms | same | 13 MB | 2.98 MB |
| bsdiff | 77.58% | 1.23 MB | 1.17 s | same | 73 ms | same | 6.52 MB | 3.1 MB |
| **ndelta -1** | 77.72% | 1.23 MB | 17 ms | 12 ms | 1.6 ms | 1.8 ms | 7.15 MB | 2.65 MB |
| zstd -9 | 77.92% | 1.23 MB | 17 ms | 26 ms | 2.4 ms | 2.2 ms | 13.6 MB | 3 MB |
| zstd -3 | 78.36% | 1.24 MB | 6.4 ms | 7.3 ms | 2.5 ms | 2.1 ms | 3.72 MB | 3 MB |
| xdelta3 fast | 78.38% | 1.24 MB | 102 ms | same | 2.8 ms | same | 8.28 MB | 2.31 MB |
| **ndelta -0** | 78.47% | 1.24 MB | 7.7 ms | 7.9 ms | 1.4 ms | 1.6 ms | 4.59 MB | 2.5 MB |
| hdiffz fast | 78.54% | 1.24 MB | 14 ms | 8.5 ms | 1.7 ms | 1.7 ms | 3.56 MB | 2.96 MB |
| whole file, xz -9e | 89.38% | 1.41 MB | 475 ms | same | 15 ms | same | 73.1 MB | 1.47 MB |
| whole file, zstd -19 | 89.67% | 1.42 MB | 221 ms | 205 ms | 2.2 ms | 1.9 ms | 19.7 MB | 2.74 MB |
| whole file, zstd -3 | 91.00% | 1.44 MB | 3.6 ms | 4.8 ms | 1.7 ms | 1.5 ms | 3.13 MB | 2.8 MB |

</details>

## Apps and ZIP files

15 Android apps, 4 JAR, 3 wheel, 3 VSIX and 3 Office files, and 2 ZIP files packed for this test, 2 versions each. 30 patches; average new file size is 14.6 MB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/zip-family-dark.svg">
  <img src="charts/zip-family-light.svg" alt="Apps and ZIP files: patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -5** | 6.74% | 985 KB | 23.9 s | 13.6 s | 926 ms | 328 ms | 745 MB | 65.3 MB |
| **ndelta -4** | 6.83% | 998 KB | 13 s | 7.87 s | 875 ms | 287 ms | 746 MB | 65.1 MB |
| **ndelta -6** | 7.07% | 1.03 MB | 34.9 s | 12.6 s | 1.26 s | 318 ms | 746 MB | 66.1 MB |
| **ndelta -3** | 7.78% | 1.14 MB | 8.64 s | 1.61 s | 807 ms | 185 ms | 219 MB | 62 MB |
| **ndelta -2** | 29.66% | 4.34 MB | 8.19 s | 2.11 s | 88 ms | 43 ms | 198 MB | 15.9 MB |
| hdiffz window | 35.70% | 5.22 MB | 4.66 s | 1.72 s | 16 ms | 14 ms | 85.8 MB | 20 MB |
| zstd -22 | 35.78% | 5.23 MB | 3.19 s | 4.53 s | 19 ms | 17 ms | 424 MB | 23.3 MB |
| hdiffz max | 35.79% | 5.23 MB | 2.13 s | 1.13 s | 12 ms | 11 ms | 80.4 MB | 10.8 MB |
| **ndelta -3 --no-containers** | 35.80% | 5.23 MB | 2.12 s | 750 ms | 34 ms | 19 ms | 148 MB | 13.4 MB |
| hdiffz default | 35.80% | 5.23 MB | 2.06 s | 1.05 s | 12 ms | 13 ms | 81.6 MB | 12 MB |
| **ndelta -1** | 36.33% | 5.31 MB | 84 ms | 44 ms | 11 ms | 8.2 ms | 66.7 MB | 11.1 MB |
| bsdiff | 36.35% | 5.31 MB | 10.1 s | same | 342 ms | same | 86.6 MB | 26.8 MB |
| xdelta3 max | 36.40% | 5.32 MB | 1.74 s | same | 56 ms | same | 167 MB | 25.8 MB |
| xdelta3 default | 36.49% | 5.33 MB | 1.57 s | same | 57 ms | same | 117 MB | 25.8 MB |
| zstd -9 | 36.71% | 5.37 MB | 99 ms | 135 ms | 18 ms | 15 ms | 33.9 MB | 23.3 MB |
| zstd -3 | 36.86% | 5.39 MB | 38 ms | 34 ms | 18 ms | 15 ms | 22.9 MB | 23.3 MB |
| hdiffz fast | 37.15% | 5.43 MB | 92 ms | 38 ms | 9.4 ms | 7.9 ms | 7.45 MB | 10.6 MB |
| **ndelta -0** | 37.54% | 5.49 MB | 56 ms | 55 ms | 12 ms | 12 ms | 38.8 MB | 21.9 MB |
| xdelta3 fast | 37.71% | 5.51 MB | 606 ms | same | 21 ms | same | 95 MB | 22.2 MB |
| zstd -19 | 38.17% | 5.58 MB | 3.92 s | 5.06 s | 20 ms | 16 ms | 114 MB | 23.3 MB |
| zucchini (15 of 30) | 42.45% | 6.21 MB | 21.9 s | same | 129 ms | same | 289 MB | 51.9 MB |
| brotli -q11 (28 of 30) | 46.37% | 6.78 MB | 16.9 s | same | 47 ms | same | 127 MB | 19.9 MB |
| brotli -q9 (28 of 30) | 46.70% | 6.83 MB | 2.24 s | same | 28 ms | same | 155 MB | 20 MB |
| brotli -q5 (28 of 30) | 46.82% | 6.84 MB | 1.48 s | same | 26 ms | same | 123 MB | 19.9 MB |
| whole file, xz -9e | 75.09% | 11 MB | 5.68 s | same | 160 ms | same | 155 MB | 10.6 MB |
| whole file, zstd -19 | 76.28% | 11.2 MB | 3.13 s | 2.51 s | 17 ms | 12 ms | 94.9 MB | 12.8 MB |
| whole file, zstd -3 | 79.35% | 11.6 MB | 37 ms | 24 ms | 13 ms | 9 ms | 4.9 MB | 6.47 MB |

</details>

## zstd packages

15 Arch Linux packages and 5 tarballs packed with zstd for this test, 2 or 3 versions each. 40 patches; average new file size is 1.77 MB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/pkg-zst-dark.svg">
  <img src="charts/pkg-zst-light.svg" alt="zstd packages: patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 26.83% | 476 KB | 15.5 s | 10.1 s | 1.35 s | 1.25 s | 196 MB | 74.3 MB |
| **ndelta -5 --zstd-high** | 27.04% | 480 KB | 5.95 s | 4.76 s | 1.28 s | 1.2 s | 153 MB | 69.1 MB |
| unpack, diff, repack (38 of 40) | 29.26% | 519 KB | 7.7 s | 7.8 s | 1.6 s | 1.51 s | 175 MB | 174 MB |
| brotli -q11 | 81.56% | 1.45 MB | 3.77 s | same | 12 ms | same | 37.3 MB | 3.87 MB |
| **ndelta -4** | 81.64% | 1.45 MB | 1.19 s | 1.16 s | 2.5 ms | 3 ms | 47.5 MB | 5.08 MB |
| **ndelta -5** | 81.64% | 1.45 MB | 1.2 s | 1.16 s | 2.5 ms | 3 ms | 47.5 MB | 5.11 MB |
| **ndelta -2** | 81.77% | 1.45 MB | 259 ms | 193 ms | 1.6 ms | 1.7 ms | 26.6 MB | 3.12 MB |
| brotli -q9 | 81.80% | 1.45 MB | 125 ms | same | 5.6 ms | same | 43.1 MB | 3.74 MB |
| hdiffz window | 81.83% | 1.45 MB | 762 ms | 540 ms | 2.7 ms | 3.2 ms | 25.6 MB | 5.12 MB |
| **ndelta -3** | 81.83% | 1.45 MB | 659 ms | 494 ms | 5.1 ms | 3.7 ms | 23.7 MB | 5.06 MB |
| **ndelta -3 --no-containers** | 81.83% | 1.45 MB | 629 ms | 471 ms | 5.1 ms | 3.6 ms | 23.8 MB | 5.03 MB |
| hdiffz default | 81.84% | 1.45 MB | 370 ms | 283 ms | 2 ms | 2.5 ms | 23.4 MB | 4.34 MB |
| brotli -q5 | 81.84% | 1.45 MB | 75 ms | same | 5.6 ms | same | 10.7 MB | 3.74 MB |
| zstd -22 | 81.84% | 1.45 MB | 383 ms | 445 ms | 2.9 ms | 2.5 ms | 37.8 MB | 5.16 MB |
| hdiffz max | 81.85% | 1.45 MB | 376 ms | 290 ms | 2.5 ms | 2.6 ms | 23.2 MB | 5.12 MB |
| zstd -19 | 81.85% | 1.45 MB | 390 ms | 430 ms | 2.9 ms | 2.5 ms | 37.8 MB | 5.16 MB |
| xdelta3 max | 82.00% | 1.46 MB | 354 ms | same | 3.6 ms | same | 20.5 MB | 5.14 MB |
| **ndelta -1** | 82.05% | 1.46 MB | 14 ms | 12 ms | 1.4 ms | 1.6 ms | 9.66 MB | 2.99 MB |
| xdelta3 default | 82.15% | 1.46 MB | 331 ms | same | 3.5 ms | same | 17.4 MB | 5.14 MB |
| bsdiff | 82.25% | 1.46 MB | 1.14 s | same | 83 ms | same | 13.8 MB | 6.37 MB |
| zstd -9 | 82.32% | 1.46 MB | 16 ms | 27 ms | 2.7 ms | 2.3 ms | 14.4 MB | 5.16 MB |
| **ndelta -0** | 82.36% | 1.46 MB | 5.9 ms | 6.2 ms | 1.3 ms | 1.6 ms | 6.45 MB | 3.38 MB |
| xdelta3 fast | 82.60% | 1.47 MB | 86 ms | same | 2.8 ms | same | 9.79 MB | 3.69 MB |
| hdiffz fast | 83.19% | 1.48 MB | 14 ms | 10 ms | 1.8 ms | 1.9 ms | 4.47 MB | 3.81 MB |
| zstd -3 | 83.73% | 1.49 MB | 5.9 ms | 8.4 ms | 2.7 ms | 2.2 ms | 4.51 MB | 5.16 MB |
| whole file, zstd -19 | 99.98% | 1.77 MB | 164 ms | 154 ms | 2 ms | 1.5 ms | 20.1 MB | 4.11 MB |
| whole file, xz -9e | 99.99% | 1.77 MB | 504 ms | same | 2.4 ms | same | 76.8 MB | 1.86 MB |
| whole file, zstd -3 | 100.00% | 1.77 MB | 1.9 ms | 2.6 ms | 1.9 ms | 1.3 ms | 3.46 MB | 4.11 MB |

</details>

## Debian packages and tarballs

10 .deb, 10 .tar.gz and 10 .tar.xz files, 3 of the .tar.xz packed for this test, 2 versions each. 30 patches; average new file size is 3.72 MB.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/pkg-deb-tar-dark.svg">
  <img src="charts/pkg-deb-tar-light.svg" alt="Debian packages and tarballs: patch size against time">
</picture>

<details>
<summary>All tools and settings</summary>

| Tool | Patch size | Average patch | Make, 1 core | Make, 8 cores | Apply, 1 core | Apply, 8 cores | Memory to make | Memory to apply |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **ndelta -6** | 17.77% | 661 KB | 25.7 s | 19.1 s | 4.11 s | 2.48 s | 671 MB | 52.9 MB |
| unpack, diff, repack (8 of 30) | 65.58% | 2.44 MB | 22 s | 28.2 s | 1.41 s | 2.05 s | 152 MB | 98.5 MB |
| **ndelta -5** | 70.91% | 2.64 MB | 3.9 s | 3.11 s | 181 ms | 71 ms | 256 MB | 15.2 MB |
| **ndelta -4** | 70.92% | 2.64 MB | 2.87 s | 2.62 s | 178 ms | 70 ms | 256 MB | 15.2 MB |
| **ndelta -3** | 71.17% | 2.65 MB | 1.6 s | 739 ms | 153 ms | 51 ms | 89.8 MB | 11 MB |
| **ndelta -2** | 83.41% | 3.1 MB | 577 ms | 298 ms | 18 ms | 14 ms | 74.2 MB | 4.93 MB |
| brotli -q11 | 89.30% | 3.32 MB | 6.39 s | same | 14 ms | same | 64.8 MB | 7.47 MB |
| zstd -22 | 89.44% | 3.33 MB | 713 ms | 886 ms | 5.1 ms | 4.2 ms | 142 MB | 9.42 MB |
| zstd -19 | 89.44% | 3.33 MB | 1.12 s | 1.23 s | 5.2 ms | 4.1 ms | 91.8 MB | 9.49 MB |
| brotli -q9 | 89.47% | 3.33 MB | 314 ms | same | 8.7 ms | same | 123 MB | 7.47 MB |
| hdiffz window | 89.49% | 3.33 MB | 1.42 s | 751 ms | 4 ms | 4.2 ms | 74.7 MB | 7.16 MB |
| **ndelta -3 --no-containers** | 89.49% | 3.33 MB | 788 ms | 480 ms | 3.2 ms | 3.5 ms | 52.5 MB | 5.16 MB |
| hdiffz default | 89.55% | 3.33 MB | 702 ms | 479 ms | 3.3 ms | 4 ms | 76.9 MB | 6.04 MB |
| hdiffz max | 89.55% | 3.33 MB | 686 ms | 490 ms | 3.6 ms | 3.4 ms | 76.9 MB | 7.88 MB |
| brotli -q5 | 89.58% | 3.33 MB | 179 ms | same | 7.8 ms | same | 91.8 MB | 7.47 MB |
| xdelta3 max | 89.63% | 3.33 MB | 899 ms | same | 7.5 ms | same | 52.3 MB | 12.4 MB |
| zstd -9 | 89.66% | 3.33 MB | 32 ms | 50 ms | 5.1 ms | 3.9 ms | 18.6 MB | 9.49 MB |
| xdelta3 default | 89.68% | 3.33 MB | 847 ms | same | 7.4 ms | same | 39.7 MB | 12.4 MB |
| xdelta3 fast | 89.78% | 3.34 MB | 265 ms | same | 5.9 ms | same | 28.6 MB | 9.13 MB |
| **ndelta -1** | 89.79% | 3.34 MB | 27 ms | 20 ms | 2.3 ms | 2.7 ms | 24.8 MB | 4.47 MB |
| zstd -3 | 89.88% | 3.34 MB | 11 ms | 13 ms | 5 ms | 3.8 ms | 8.38 MB | 9.42 MB |
| **ndelta -0** | 89.90% | 3.34 MB | 11 ms | 11 ms | 2.7 ms | 3 ms | 15.8 MB | 6.96 MB |
| hdiffz fast | 89.95% | 3.34 MB | 30 ms | 14 ms | 3 ms | 2.9 ms | 5.9 MB | 7.09 MB |
| bsdiff | 90.41% | 3.36 MB | 3.16 s | same | 190 ms | same | 28.2 MB | 10.1 MB |
| whole file, zstd -19 | 99.49% | 3.7 MB | 468 ms | 398 ms | 3.5 ms | 2.5 ms | 55.6 MB | 6.73 MB |
| whole file, xz -9e | 99.54% | 3.7 MB | 1.13 s | same | 6.9 ms | same | 94.1 MB | 3.83 MB |
| whole file, zstd -3 | 99.58% | 3.7 MB | 3.5 ms | 4.8 ms | 3.1 ms | 2 ms | 4.77 MB | 6.14 MB |

</details>

## Long histories

Each version is encoded as a patch against earlier versions. Averages cover patches only and exclude the initial version.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/histories-dark.svg">
  <img src="charts/histories-light.svg" alt="Average patch size in long histories">
</picture>

<details>
<summary>Table: 45 text files with 30 versions each</summary>

| Tool | Old versions used | Average patch | Make, 1 core | Apply, 1 core |
|---|---|---:|---:|---:|
| **ndelta -6** | up to 16 | 242 bytes | 59 ms | 1.5 ms |
| **ndelta -5** | up to 16 | 252 bytes | 23 ms | 0.99 ms |
| **ndelta -6** | 1 | 262 bytes | 38 ms | 1.4 ms |
| **ndelta -5** | 1 | 273 bytes | 14 ms | 0.91 ms |
| **ndelta -3** | up to 16 | 285 bytes | 3.8 ms | 0.6 ms |
| **ndelta -3** | 1 | 308 bytes | 1.9 ms | 0.5 ms |
| brotli -q11 | up to 16, joined into one file | 330 bytes | 45 ms | 1.4 ms |
| brotli -q11 | 1 | 353 bytes | 20 ms | 0.48 ms |
| **ndelta -1** | up to 16 | 354 bytes | 2.1 ms | 0.57 ms |
| zstd -19 | 1 | 383 bytes | 32 ms | 0.68 ms |
| **ndelta -1** | 1 | 384 bytes | 0.82 ms | 0.47 ms |
| zstd -19 | up to 16, joined into one file | 395 bytes | 217 ms | 1.7 ms |
| zstd -3 | up to 16, joined into one file | 480 bytes | 3.7 ms | 1.5 ms |
| zstd -3 | 1 | 507 bytes | 0.98 ms | 0.63 ms |
| hdiffz max | up to 16, joined into one file | 518 bytes | 116 ms | 1.1 ms |
| hdiffz max | 1 | 535 bytes | 3 ms | 0.47 ms |
| xdelta3 default | 1 | 585 bytes | 1.6 ms | 0.52 ms |
| xdelta3 default | up to 16, joined into one file | 587 bytes | 5.4 ms | 1.4 ms |
| hdiffz fast | 1 | 628 bytes | 0.99 ms | 0.46 ms |
| hdiffz fast | up to 16, joined into one file | 645 bytes | 7.9 ms | 1 ms |

</details>

<details>
<summary>Table: 2 Go programs, 2 JAR files and 1 Arch package with 10 versions each</summary>

| Tool | Old versions used | Average patch | Make, 1 core | Apply, 1 core |
|---|---|---:|---:|---:|
| **ndelta -5** | 1 | 825 KB | 16.2 s | 228 ms |
| **ndelta -3** | 1 | 887 KB | 3.75 s | 158 ms |
| **ndelta -1** | 1 | 1.47 MB | 218 ms | 36 ms |
| hdiffz max | 1 | 1.62 MB | 3.14 s | 27 ms |
| zstd -19 | 1 | 2.1 MB | 7.61 s | 30 ms |
| zstd -3 | 1 | 2.91 MB | 77 ms | 29 ms |
| xdelta3 default | 1 | 3 MB | 1.24 s | 136 ms |
| hdiffz fast | 1 | 3.33 MB | 164 ms | 26 ms |

</details>

## Sending updates

Calculated from patch size, tool speed, and link speed rather than measured on a network. Each cell compares the fastest ndelta setting against the fastest setting of any other tool. Details are in [METHOD.md](METHOD.md#sending-updates).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/send-once-dark.svg">
  <img src="charts/send-once-light.svg" alt="Fastest tool for sending one update, one core">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/send-once-8-cores-dark.svg">
  <img src="charts/send-once-8-cores-light.svg" alt="Fastest tool for sending one update, eight cores">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/send-many-dark.svg">
  <img src="charts/send-many-light.svg" alt="Fastest tool when many people download, one core">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="charts/send-many-8-cores-dark.svg">
  <img src="charts/send-many-8-cores-light.svg" alt="Fastest tool when many people download, eight cores">
</picture>
