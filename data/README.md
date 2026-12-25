# Raw data

| File | Contents |
|---|---|
| `main.csv.zst` | main benchmark run, 1,092,031 measurements |
| `second-timing.csv.zst` | random subset of jobs, timed again the next day |
| `library.csv` | ndelta and zstd called as libraries rather than CLI programs, on 30 small pairs |

Hardware, tool versions, and exact commands are documented in [METHOD.md](../METHOD.md).

Unpack with `zstd -d main.csv.zst`. Each row is one run of one tool.

## Columns

| Column | Meaning |
|---|---|
| `set`, `case` | file group and file name, matching [files/](../files) |
| `history`, `history_step` | empty for single pairs. `prev_only` patches against the previous version, `history16` gives ndelta up to 16 older versions, `joined16` gives other tools the same versions joined into one file, `git_repack` is the size of a packed git repository |
| `old`, `new` | the two versions; `old` is empty when compressing the new file standalone |
| `old_bytes`, `new_bytes` | file sizes in bytes |
| `tool`, `preset`, `cores` | tool, setting, and core count. `standalone` compresses the new file without an old one; `recompress` is "unpack, diff, repack" |
| `step` | `encode` creates the patch, `decode` applies it, `recover` rebuilds the latest version of a history |
| `attempt` | repeat number |
| `counts` | 1 if included in the results, 0 if repeated due to clock drift or if it is one of the 35 rejected runs |
| `status`, `reason` | `ok`, `tool_limit` when the tool cannot handle the file, `reconstruct_fail` when "unpack, diff, repack" could not rebuild the archive, `error` for the 35 rejected runs |
| `patch_bytes` | patch size in bytes |
| `wall_ns`, `user_ns`, `sys_ns` | elapsed time in nanoseconds: total wall time, user space, kernel |
| `max_rss_kib` | peak resident memory, in KiB |
| `cpu_mhz`, `clock_off` | measured CPU clock during the run, and 1 if it drifted by more than 1% |
| `output_verified` | 1 if the decoded output matched the target file |
| `time_utc` | UTC timestamp of the run |

## Rows excluded from comparisons

- `git_repack` includes the first version of the file in its size; the patch totals for the other tools do not.
- `recover` lets ndelta rebuild the latest version in one process, while the other tools spawn one process per step. On small files, that mainly measures process startup overhead.
- `error` marks 35 ndelta jobs on 8 cores that finished normally but had used more than 25 threads, so the harness rejected them. They ran again a few hours later without that limit and without a 1-core job running alongside them. The replacement timings are within about 3% of the rejected runs.

None of these rows are used in the results.
