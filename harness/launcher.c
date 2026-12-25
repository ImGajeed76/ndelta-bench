/* launcher.c: starts and times every command. Small, so its own memory does not show up in the results.
 *
 *  - Compiled statically (< 2 MiB RSS) so fork() never stamps Python's RSS onto child ru_maxrss.
 *  - Two O_CLOEXEC sync pipes (ready_pipe, go_pipe): child joins leaf cgroup, asserts
 *    cpuset.cpus.effective and sched_getaffinity(0) match requested CPUs, signals ready,
 *    then blocks until parent records pre acpi_cppc/feedback_ctrs + t0 = CLOCK_MONOTONIC
 *    and releases go_pipe. Keeps fork + cgroup join completely outside the timed region.
 *  - Post-exit CPPC reads happen AFTER t1 (never charged to wall_ns!).
 *    On RAM jobs (fsync_path == "-"): wall_ns == pre_fsync_ns == t_exec - t0.
 *    On Disk jobs: fsync(file) + fsync(parent_dir) runs right after wait4, t1 is recorded
 *    immediately after fsync, and any open/fsync error fails the attempt (exit 122).
 *  - Bounded readiness wait (10s), monotonic poll deadline with EINTR retry, pidfd_open error
 *    handling, full EINTR retries on wait4/read, and no FD leak on partial pipe2 failure.
 *
 * Request line (tab-separated, no tabs/newlines in fields):
 *   CGROUP_PATH  CPUS  TIMEOUT_MS  FRESH  STDIN  STDOUT  STDERR  FSYNC_PATH  ENV...  --  ARG...
 *
 * Reply line:
 *   CODE TIMED_OUT WALL_NS PRE_FSYNC_NS MAXRSS_KIB UTIME_US STIME_US SUM_DREF SUM_DDEL
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <libgen.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define MAX_FIELDS 4096
#define MAX_CPUS   256
#define READY_TIMEOUT_MS 10000

static int sys_pidfd_open(pid_t pid, unsigned int flags) {
    return (int)syscall(SYS_pidfd_open, pid, flags);
}

static long long now_ms_mono(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000LL + ts.tv_nsec / 1000000LL;
}

static long long diff_ns(struct timespec a, struct timespec b) {
    return (b.tv_sec - a.tv_sec) * 1000000000LL + (b.tv_nsec - a.tv_nsec);
}

static int parse_cpulist(const char *s, cpu_set_t *set, int *list, int *count) {
    CPU_ZERO(set);
    if (count) *count = 0;
    if (!s || strcmp(s, "-") == 0 || *s == '\0') return 0;
    char buf[512];
    snprintf(buf, sizeof buf, "%s", s);
    char *p = buf;
    while (p && *p) {
        char *tok = strsep(&p, ",");
        if (!tok || !*tok) continue;
        char *dash = strchr(tok, '-');
        int a = atoi(tok);
        int b = dash ? atoi(dash + 1) : a;
        if (a < 0 || b < a || b >= CPU_SETSIZE) return -1;
        for (int c = a; c <= b; c++) {
            CPU_SET(c, set);
            if (list && count && *count < MAX_CPUS) list[(*count)++] = c;
        }
    }
    return 0;
}

static int read_cppc(const int *cpus, int ncpus, uint64_t *ref_out, uint64_t *del_out) {
    int ok = 0;
    for (int i = 0; i < ncpus; i++) {
        char path[128], buf[128];
        snprintf(path, sizeof path, "/sys/devices/system/cpu/cpu%d/acpi_cppc/feedback_ctrs", cpus[i]);
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) { ref_out[i] = del_out[i] = 0; continue; }
        ssize_t n;
        do { n = read(fd, buf, sizeof(buf) - 1); } while (n < 0 && errno == EINTR);
        close(fd);
        if (n <= 0) { ref_out[i] = del_out[i] = 0; continue; }
        buf[n] = '\0';
        unsigned long long r = 0, d = 0;
        if (sscanf(buf, "ref:%llu del:%llu", &r, &d) == 2) {
            ref_out[i] = (uint64_t)r;
            del_out[i] = (uint64_t)d;
            ok++;
        } else {
            ref_out[i] = del_out[i] = 0;
        }
    }
    return ok;
}

static int write_str_file(const char *path, const char *s) {
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    size_t len = strlen(s);
    ssize_t w;
    do { w = write(fd, s, len); } while (w < 0 && errno == EINTR);
    int e = errno;
    close(fd);
    errno = e;
    return (w == (ssize_t)len) ? 0 : -1;
}

static int read_str_file(const char *path, char *buf, size_t cap) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    ssize_t n;
    do { n = read(fd, buf, cap - 1); } while (n < 0 && errno == EINTR);
    close(fd);
    if (n < 0) return -1;
    buf[n] = '\0';
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' '))
        buf[--n] = '\0';
    return 0;
}

static void kill_leaf_and_pid(const char *cg_path, pid_t pid) {
    if (cg_path && strcmp(cg_path, "-") != 0) {
        char kill_p[512];
        snprintf(kill_p, sizeof kill_p, "%s/cgroup.kill", cg_path);
        (void)write_str_file(kill_p, "1\n");
    }
    if (pid > 0) kill(pid, SIGKILL);
}

static int fsync_file_and_dir(const char *path) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -1;
    int rc1 = fsync(fd);
    int e1 = errno;
    close(fd);
    if (rc1 != 0) { errno = e1; return -1; }

    char *copy = strdup(path);
    if (!copy) return -1;
    char *dir = dirname(copy);
    int dfd = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    free(copy);
    if (dfd < 0) return -1;
    int rc2 = fsync(dfd);
    int e2 = errno;
    close(dfd);
    if (rc2 != 0) { errno = e2; return -1; }
    return 0;
}

static int poll_fd_deadline(int fd, long long timeout_ms) {
    /* Wait for POLLIN up to timeout_ms using monotonic deadline.
     * Returns 1 if ready, 0 if timed out, -1 on non-EINTR error. */
    long long deadline = (timeout_ms > 0) ? (now_ms_mono() + timeout_ms) : -1;
    for (;;) {
        int wait_ms = -1;
        if (deadline >= 0) {
            long long rem = deadline - now_ms_mono();
            if (rem <= 0) return 0;
            wait_ms = (rem > 2147483647LL) ? 2147483647 : (int)rem;
        }
        struct pollfd pfd = { .fd = fd, .events = POLLIN };
        int pr = poll(&pfd, 1, wait_ms);
        if (pr < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (pr == 0) return 0;
        return 1;
    }
}

int main(int argc, char **argv) {
    if (argc > 1 && strcmp(argv[1], "-n") == 0) {
        if (prctl(PR_SET_THP_DISABLE, 1, 0, 0, 0) != 0) {
            perror("launcher: PR_SET_THP_DISABLE");
            return 1;
        }
    }
    char *line = NULL;
    size_t cap = 0;
    ssize_t len;
    static char *f[MAX_FIELDS];
    static char *envp[MAX_FIELDS];

    while ((len = getline(&line, &cap, stdin)) > 0) {
        if (line[len - 1] == '\n') line[--len] = '\0';
        int n = 0;
        for (char *p = line, *t; n < MAX_FIELDS - 1 && (t = strsep(&p, "\t")) != NULL;)
            f[n++] = t;
        f[n] = NULL;

        int sep = 8;
        while (sep < n && strcmp(f[sep], "--") != 0) sep++;
        if (n < 10 || sep >= n - 1) {
            printf("127 0 0 0 0 0 0 0 0\n");
            fflush(stdout);
            continue;
        }

        const char *cg_path = f[0];
        const char *cpu_str = f[1];
        long long timeout_ms = atoll(f[2]);
        const char *fresh_path = f[3];
        const char *in_path = f[4];
        const char *out_path = f[5];
        const char *err_path = f[6];
        const char *fsync_path = f[7];
        char **cmd_argv = &f[sep + 1];

        cpu_set_t want_set;
        int cpu_ids[MAX_CPUS];
        int ncpus = 0;
        int have_cpus = (strcmp(cpu_str, "-") != 0);
        if (have_cpus && parse_cpulist(cpu_str, &want_set, cpu_ids, &ncpus) != 0) {
            printf("124 0 0 0 0 0 0 0 0\n");
            fflush(stdout);
            continue;
        }

        if (strcmp(fresh_path, "-") != 0) unlink(fresh_path);

        int ei = 0;
        envp[ei++] = "LANG=C";
        envp[ei++] = "LC_ALL=C";
        int has_path = 0;
        for (int i = 8; i < sep && ei < MAX_FIELDS - 2; i++) {
            if (strncmp(f[i], "PATH=", 5) == 0) has_path = 1;
            envp[ei++] = f[i];
        }
        if (!has_path) envp[ei++] = "PATH=/usr/bin:/bin";
        envp[ei] = NULL;

        int ready_pipe[2] = {-1, -1}, go_pipe[2] = {-1, -1};
        if (pipe2(ready_pipe, O_CLOEXEC) != 0) {
            printf("127 0 0 0 0 0 0 0 0\n");
            fflush(stdout);
            continue;
        }
        if (pipe2(go_pipe, O_CLOEXEC) != 0) {
            close(ready_pipe[0]); close(ready_pipe[1]);
            printf("127 0 0 0 0 0 0 0 0\n");
            fflush(stdout);
            continue;
        }

        pid_t pid = fork();
        if (pid == 0) {
            close(ready_pipe[0]);
            close(go_pipe[1]);

            if (strcmp(cg_path, "-") != 0) {
                char procs_p[512], pid_s[32];
                snprintf(procs_p, sizeof procs_p, "%s/cgroup.procs", cg_path);
                snprintf(pid_s, sizeof pid_s, "%d\n", (int)getpid());
                if (write_str_file(procs_p, pid_s) != 0) {
                    char c = 'C'; (void)write(ready_pipe[1], &c, 1); _exit(126);
                }
                if (have_cpus) {
                    char eff_p[512], eff_s[256];
                    snprintf(eff_p, sizeof eff_p, "%s/cpuset.cpus.effective", cg_path);
                    cpu_set_t eff_set;
                    if (read_str_file(eff_p, eff_s, sizeof eff_s) != 0 ||
                        parse_cpulist(eff_s, &eff_set, NULL, NULL) != 0 ||
                        !CPU_EQUAL(&eff_set, &want_set)) {
                        char c = 'E'; (void)write(ready_pipe[1], &c, 1); _exit(125);
                    }
                }
            }

            if (have_cpus) {
                if (sched_setaffinity(0, sizeof want_set, &want_set) != 0) {
                    char c = 'A'; (void)write(ready_pipe[1], &c, 1); _exit(124);
                }
                cpu_set_t got_set;
                CPU_ZERO(&got_set);
                if (sched_getaffinity(0, sizeof got_set, &got_set) != 0 || !CPU_EQUAL(&got_set, &want_set)) {
                    char c = 'A'; (void)write(ready_pipe[1], &c, 1); _exit(124);
                }
            }

            int fd_in = open(strcmp(in_path, "-") ? in_path : "/dev/null", O_RDONLY | O_CLOEXEC);
            int fd_out = open(strcmp(out_path, "-") ? out_path : "/dev/null", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
            int fd_err = open(strcmp(err_path, "-") ? err_path : "/dev/null", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
            if (fd_in < 0 || fd_out < 0 || fd_err < 0 ||
                dup2(fd_in, 0) < 0 || dup2(fd_out, 1) < 0 || dup2(fd_err, 2) < 0) {
                char c = 'I'; (void)write(ready_pipe[1], &c, 1); _exit(127);
            }

            char rdy = 'R';
            if (write(ready_pipe[1], &rdy, 1) != 1) _exit(127);
            close(ready_pipe[1]);

            char go = 0;
            ssize_t gn;
            do { gn = read(go_pipe[0], &go, 1); } while (gn < 0 && errno == EINTR);
            if (gn != 1 || go != 'G') _exit(127);
            close(go_pipe[0]);

            execve(cmd_argv[0], cmd_argv, envp);
            _exit(127);
        }

        close(ready_pipe[1]);
        close(go_pipe[0]);

        if (pid < 0) {
            close(ready_pipe[0]);
            close(go_pipe[1]);
            printf("127 0 0 0 0 0 0 0 0\n");
            fflush(stdout);
            continue;
        }

        int pidfd = sys_pidfd_open(pid, 0);
        int status = 0;
        struct rusage ru;
        memset(&ru, 0, sizeof ru);

        if (timeout_ms > 0 && pidfd < 0) {
            /* Cannot enforce timeout without pidfd: fail fast instead of unbounded wait4 */
            kill_leaf_and_pid(cg_path, pid);
            close(ready_pipe[0]);
            close(go_pipe[1]);
            while (wait4(pid, &status, 0, &ru) < 0 && errno == EINTR) {}
            printf("123 0 0 0 %ld 0 0 0 0\n", ru.ru_maxrss);
            fflush(stdout);
            continue;
        }

        /* Bounded wait for child readiness */
        int rp_wait = poll_fd_deadline(ready_pipe[0], READY_TIMEOUT_MS);
        char rdy = 0;
        ssize_t rn = 0;
        if (rp_wait == 1) {
            do { rn = read(ready_pipe[0], &rdy, 1); } while (rn < 0 && errno == EINTR);
        }
        close(ready_pipe[0]);

        if (rp_wait != 1 || rn != 1 || rdy != 'R') {
            kill_leaf_and_pid(cg_path, pid);
            close(go_pipe[1]);
            if (pidfd >= 0) close(pidfd);
            while (wait4(pid, &status, 0, &ru) < 0 && errno == EINTR) {}
            int code = (rp_wait == 0) ? 123 : (WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status));
            printf("%d 0 0 0 %ld 0 0 0 0\n", code, ru.ru_maxrss);
            fflush(stdout);
            continue;
        }

        uint64_t ref0[MAX_CPUS], del0[MAX_CPUS], ref1[MAX_CPUS], del1[MAX_CPUS];
        int cppc_ok0 = (ncpus > 0) ? read_cppc(cpu_ids, ncpus, ref0, del0) : 0;

        struct timespec t0, t_exec, t1;
        clock_gettime(CLOCK_MONOTONIC, &t0);

        char go = 'G';
        (void)write(go_pipe[1], &go, 1);
        close(go_pipe[1]);

        int timed_out = 0;
        int poll_err = 0;
        if (timeout_ms > 0) {
            int pr = poll_fd_deadline(pidfd, timeout_ms);
            if (pr == 0) {
                timed_out = 1;
                kill_leaf_and_pid(cg_path, pid);
            } else if (pr < 0) {
                poll_err = 1;
                kill_leaf_and_pid(cg_path, pid);
            }
        }
        if (pidfd >= 0) close(pidfd);

        while (wait4(pid, &status, 0, &ru) < 0 && errno == EINTR) {}
        clock_gettime(CLOCK_MONOTONIC, &t_exec);

        int code = poll_err ? 123 : (WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status));
        if (!timed_out && !poll_err && code == 0 && strcmp(fsync_path, "-") != 0) {
            if (fsync_file_and_dir(fsync_path) != 0) {
                code = 122;  /* explicit durability fsync failure */
            }
            clock_gettime(CLOCK_MONOTONIC, &t1);
        } else {
            /* RAM jobs: never bill post-exit CPPC sysfs reads into wall_ns! */
            t1 = t_exec;
        }

        /* Read post-exit CPPC counters AFTER t1 so telemetry never biases wall_ns */
        int cppc_ok1 = (ncpus > 0) ? read_cppc(cpu_ids, ncpus, ref1, del1) : 0;
        unsigned long long sum_dref = 0, sum_ddel = 0;
        if (cppc_ok0 == ncpus && cppc_ok1 == ncpus) {
            for (int i = 0; i < ncpus; i++) {
                if (ref1[i] >= ref0[i] && del1[i] >= del0[i]) {
                    sum_dref += (unsigned long long)(ref1[i] - ref0[i]);
                    sum_ddel += (unsigned long long)(del1[i] - del0[i]);
                }
            }
        }

        long long pre_fsync_ns = diff_ns(t0, t_exec);
        long long wall_ns = diff_ns(t0, t1);
        long long utime_us = (long long)ru.ru_utime.tv_sec * 1000000LL + ru.ru_utime.tv_usec;
        long long stime_us = (long long)ru.ru_stime.tv_sec * 1000000LL + ru.ru_stime.tv_usec;
        printf("%d %d %lld %lld %ld %lld %lld %llu %llu\n",
               code, timed_out, wall_ns, pre_fsync_ns, ru.ru_maxrss, utime_us, stime_us, sum_dref, sum_ddel);
        fflush(stdout);
    }
    free(line);
    return 0;
}
