/* Minimal POSIX platform shim statically linked into the Lean `timing-verifier` native binary.
 * Provides:
 *   - candidate clock readings (CLOCK_BOOTTIME, which counts suspend) and the measured granularity of
 *     the candidate and reference clocks
 *   - the isolation precondition check (Linux, root, root-only log directory, verified privilege drop,
 *     effective seccomp filter)
 *   - sandboxed subprocess execution (no inherited descriptors, setsid + setgroups([]) + setgid + setuid,
 *     no-new-privileges, seccomp envelope)
 *   - unprivileged process-group/user reaping (kill(-1, SIGKILL) as nobody)
 *   - directory permission locking (chmod 0700)
 *   - non-blocking pipe I/O with deadlines, bounded newline framing, and a bounded reveal to a file
 *   - one runner for every other child: framed input from the manager, framed output, a deadline
 *   - random bytes for the per-trial nonce
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <lean/lean.h>

#ifdef __linux__
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <sched.h>
#include <stddef.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>

#if defined(__x86_64__)
#define SECCOMP_ARCH AUDIT_ARCH_X86_64
#elif defined(__aarch64__)
#define SECCOMP_ARCH AUDIT_ARCH_AARCH64
#else
#error "the seccomp envelope is written for x86_64 and aarch64"
#endif

#define FAIL_WITH(err) BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | (err))
#define ALLOW BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW)
/* With the syscall number in the accumulator: fail the call with `err` if it is `nr`. */
#define DENY(nr, err) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (nr), 0, 1), FAIL_WITH(err)
#define LOAD_ARG0 BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[0]))
#define NAMESPACE_FLAGS \
    (CLONE_NEWNS | CLONE_NEWCGROUP | CLONE_NEWUTS | CLONE_NEWIPC | CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNET)

/* The worker envelope. Every denied call fails with an error; nothing kills the process. Denied:
 * sockets outside the local family, CPU-affinity changes, clock setting, namespace changes, ptrace,
 * cross-process memory access, perf events. clone3 and io_uring take their arguments through memory a
 * filter cannot read (clone3 could carry namespace flags, io_uring can create sockets), so they report
 * ENOSYS and libc falls back to clone and to ordinary syscalls. */
static int install_seccomp_filter(void) {
    struct sock_filter filter[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SECCOMP_ARCH, 1, 0),
        FAIL_WITH(EPERM),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
#if defined(__x86_64__)
        BPF_JUMP(BPF_JMP | BPF_JGE | BPF_K, 0x40000000u, 0, 1), /* x32 ABI numbers */
        FAIL_WITH(EPERM),
#endif
        DENY(__NR_sched_setaffinity, EPERM),
        DENY(__NR_clock_settime, EPERM),
        DENY(__NR_settimeofday, EPERM),
        DENY(__NR_adjtimex, EPERM),
        DENY(__NR_clock_adjtime, EPERM),
        DENY(__NR_unshare, EPERM),
        DENY(__NR_setns, EPERM),
        DENY(__NR_ptrace, EPERM),
        DENY(__NR_process_vm_readv, EPERM),
        DENY(__NR_process_vm_writev, EPERM),
        DENY(__NR_perf_event_open, EPERM),
        DENY(__NR_clone3, ENOSYS),
        DENY(__NR_io_uring_setup, ENOSYS),
        DENY(__NR_io_uring_enter, ENOSYS),
        DENY(__NR_io_uring_register, ENOSYS),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone, 0, 4),
        LOAD_ARG0,
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, NAMESPACE_FLAGS, 0, 1),
        FAIL_WITH(EPERM),
        ALLOW,
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_socket, 1, 0),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_socketpair, 0, 3),
        LOAD_ARG0,
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AF_UNIX, 1, 0),
        FAIL_WITH(EPERM),
        ALLOW,
    };
    struct sock_fprog prog = { .len = (unsigned short)(sizeof(filter) / sizeof(filter[0])), .filter = filter };
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) return -1;
    return prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &prog, 0, 0);
}

/* 0 iff the installed filter denies an internet socket and an affinity change with EPERM and still
 * allows a local socket. */
static int seccomp_filter_effective(void) {
    cpu_set_t cpus;
    if (sched_getaffinity(0, sizeof(cpus), &cpus) != 0) return -1;
    if (sched_setaffinity(0, sizeof(cpus), &cpus) != -1 || errno != EPERM) return -1;
    if (socket(AF_INET, SOCK_STREAM, 0) != -1 || errno != EPERM) return -1;
    int local = socket(AF_UNIX, SOCK_STREAM, 0);
    if (local < 0) return -1;
    close(local);
    return 0;
}
#endif

/* The candidate interval is timed with a clock that counts suspend, so a suspended host can only
 * lengthen it. The reference interval is timed (by the Python driver) with one that does not, so a
 * suspended host cannot lengthen it. macOS has no CLOCK_BOOTTIME; there the roles fall on
 * CLOCK_MONOTONIC (counts sleep) and CLOCK_UPTIME_RAW (does not). */
#if defined(CLOCK_BOOTTIME)
#define CANDIDATE_CLOCK CLOCK_BOOTTIME
#else
#define CANDIDATE_CLOCK CLOCK_MONOTONIC
#endif
#if defined(CLOCK_UPTIME_RAW)
#define REFERENCE_CLOCK CLOCK_UPTIME_RAW
#else
#define REFERENCE_CLOCK CLOCK_MONOTONIC
#endif

static uint64_t clock_ns(clockid_t id) {
    struct timespec ts;
    if (clock_gettime(id, &ts) != 0) return 0;
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static uint64_t monotonic_ns(void) {
    return clock_ns(CANDIDATE_CLOCK);
}

static uint64_t smallest_step_ns(clockid_t id) {
    uint64_t best = UINT64_MAX, prev = clock_ns(id);
    for (int i = 0; i < 100000; i++) {
        uint64_t now = clock_ns(id);
        if (now > prev && now - prev < best) best = now - prev;
        prev = now;
    }
    return best;
}

/* ct_clock_granularity_ns : IO UInt64
 * The larger of the smallest positive steps seen on the candidate and reference clocks. */
LEAN_EXPORT lean_obj_res ct_clock_granularity_ns(lean_obj_arg world) {
    uint64_t candidate = smallest_step_ns(CANDIDATE_CLOCK), reference = smallest_step_ns(REFERENCE_CLOCK);
    return lean_io_result_mk_ok(lean_box_uint64(candidate > reference ? candidate : reference));
}

#define EXIT_DROP_FAILED 126
#define EXIT_SECCOMP_REFUSED 125

/* A child keeps stdin, stdout and stderr only, so no descriptor of the manager (or of whatever launched
 * the manager) reaches untrusted code. */
static void close_inherited_fds(void) {
#if defined(__linux__) && defined(__NR_close_range)
    if (syscall(__NR_close_range, 3U, ~0U, 0U) == 0) return;
#endif
    long max = sysconf(_SC_OPEN_MAX);
    if (max <= 0 || max > 65536) max = 65536;
    for (int fd = 3; fd < max; fd++) close(fd);
}

/* Runs in a forked child before exec. With `strict` every step must succeed and the drop is verified
 * (the uid is `uid` and root cannot be regained); otherwise the child exits. Without `strict` (isolation
 * already recorded as absent) the steps are best effort so development runs still execute. The CPU set
 * is inherited from the manager, and the filter denies changing it. */
static void enter_sandbox(uid_t uid, int strict) {
    close_inherited_fds();
    setsid();
    if (geteuid() == 0 && uid != 0) {
        if (setgroups(0, NULL) != 0 || setgid((gid_t)uid) != 0 || setuid(uid) != 0) _exit(EXIT_DROP_FAILED);
    }
    if (strict && (uid == 0 || getuid() != uid || geteuid() != uid || getgid() != (gid_t)uid ||
                   getegid() != (gid_t)uid || setuid(0) == 0)) {
        _exit(EXIT_DROP_FAILED);
    }
#ifdef __linux__
    if (install_seccomp_filter() != 0 && strict) _exit(EXIT_SECCOMP_REFUSED);
#endif
}

static void reap_uid(uid_t uid) {
    if (geteuid() != 0 || uid == 0) return;
    pid_t pid = fork();
    if (pid == 0) {
        (void)setgroups(0, NULL);
        if (setgid((gid_t)uid) == 0 && setuid(uid) == 0) (void)kill(-1, SIGKILL);
        _exit(0);
    } else if (pid > 0) {
        int status = 0;
        (void)waitpid(pid, &status, 0);
    }
}

/* ct_isolation_check : String -> UInt32 -> IO String
 * "ok" iff this platform can isolate the worker: Linux, root, `logs_dir` owned by root with mode 0700,
 * and a probe child that enters the same sandbox as the worker ends up unprivileged, locked out of
 * `logs_dir`, and under an effective seccomp filter. Any other result names the missing precondition. */
LEAN_EXPORT lean_obj_res ct_isolation_check(b_lean_obj_arg logs_dir, uint32_t uid, lean_obj_arg world) {
    const char *reason = "ok";
#ifndef __linux__
    reason = "not-linux";
#else
    const char *dir = lean_string_cstr(logs_dir);
    struct stat st;
    if (geteuid() != 0) {
        reason = "not-root";
    } else if (stat(dir, &st) != 0 || !S_ISDIR(st.st_mode) || st.st_uid != 0 || (st.st_mode & 07777) != 0700) {
        reason = "logs-dir-not-root-0700";
    } else {
        pid_t pid = fork();
        if (pid == 0) {
            enter_sandbox((uid_t)uid, 1);
            if (access(dir, R_OK) == 0 || access(dir, X_OK) == 0) _exit(1);
            _exit(seccomp_filter_effective() == 0 ? 0 : 2);
        }
        int status = 0;
        if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status)) reason = "probe-failed";
        else if (WEXITSTATUS(status) == EXIT_DROP_FAILED) reason = "privilege-drop-failed";
        else if (WEXITSTATUS(status) == EXIT_SECCOMP_REFUSED) reason = "seccomp-refused";
        else if (WEXITSTATUS(status) == 1) reason = "logs-dir-readable";
        else if (WEXITSTATUS(status) != 0) reason = "seccomp-ineffective";
    }
#endif
    return lean_io_result_mk_ok(lean_mk_string(reason));
}

/* ct_clock_boottime_ns : IO UInt64 */
LEAN_EXPORT lean_obj_res ct_clock_boottime_ns(lean_obj_arg world) {
    return lean_io_result_mk_ok(lean_box_uint64(monotonic_ns()));
}

/* ct_boot_id : IO String */
LEAN_EXPORT lean_obj_res ct_boot_id(lean_obj_arg world) {
    char id[96] = "host";
    FILE *f = fopen("/proc/sys/kernel/random/boot_id", "r");
    if (f) {
        if (fgets(id, sizeof(id), f)) id[strcspn(id, "\r\n")] = '\0';
        fclose(f);
    }
    return lean_io_result_mk_ok(lean_mk_string(id));
}

/* ct_chmod_0700 : String -> IO Unit */
LEAN_EXPORT lean_obj_res ct_chmod_0700(b_lean_obj_arg path, lean_obj_arg world) {
    (void)chmod(lean_string_cstr(path), 0700);
    return lean_io_result_mk_ok(lean_box(0));
}

/* ct_reap_uid : UInt32 -> IO Unit
 * Kills every process owned by `uid` when running as root. Safe no-op if unprivileged. */
LEAN_EXPORT lean_obj_res ct_reap_uid(uint32_t uid, lean_obj_arg world) {
    reap_uid((uid_t)uid);
    return lean_io_result_mk_ok(lean_box(0));
}

/* Helper to build NULL-terminated argv from a Lean Array String */
static char **lean_array_to_argv(b_lean_obj_arg arr) {
    size_t n = lean_array_size(arr);
    char **argv = (char **)calloc(n + 1, sizeof(char *));
    if (!argv) return NULL;
    for (size_t i = 0; i < n; i++) {
        lean_object *s = lean_array_get_core(arr, i);
        argv[i] = strdup(lean_string_cstr(s));
    }
    argv[n] = NULL;
    return argv;
}

static void free_argv(char **argv) {
    if (!argv) return;
    for (size_t i = 0; argv[i]; i++) free(argv[i]);
    free(argv);
}

/* ct_run_unprivileged : Array String -> String -> UInt32 -> Bool -> UInt64 -> IO UInt32
 * Runs a command (e.g. veto test suite) inside the sandbox and reaps its process group. A command still
 * running after `timeout_ms` is killed and reported as exit code 124. */
LEAN_EXPORT lean_obj_res ct_run_unprivileged(b_lean_obj_arg args, b_lean_obj_arg cwd, uint32_t uid, uint8_t strict, uint64_t timeout_ms, lean_obj_arg world) {
    if (lean_array_size(args) == 0) {
        return lean_io_result_mk_ok(lean_box_uint32(0));
    }
    char **argv = lean_array_to_argv(args);
    if (!argv) return lean_io_result_mk_ok(lean_box_uint32(1));
    const char *cwd_s = lean_string_cstr(cwd);

    pid_t pid = fork();
    if (pid < 0) {
        free_argv(argv);
        return lean_io_result_mk_ok(lean_box_uint32(1));
    }
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) { dup2(devnull, 0); close(devnull); }
        if (cwd_s[0] != '\0') (void)chdir(cwd_s);
        setenv("HOME", "/tmp", 1);
        enter_sandbox((uid_t)uid, strict);
        execvp(argv[0], argv);
        _exit(127);
    }
    free_argv(argv);
    uint64_t start = monotonic_ns();
    uint64_t deadline = timeout_ms > (UINT64_MAX - start) / 1000000ULL ? UINT64_MAX : start + timeout_ms * 1000000ULL;
    int status = 0;
    pid_t reaped;
    while ((reaped = waitpid(pid, &status, WNOHANG)) == 0 || (reaped < 0 && errno == EINTR)) {
        if (monotonic_ns() >= deadline) { reaped = 0; break; }
        struct timespec nap = {0, 1000000};
        nanosleep(&nap, NULL);
    }
    /* Kill any lingering process in the child's session/group and all processes owned by uid */
    (void)kill(-pid, SIGKILL);
    if (reaped == 0) {
        (void)kill(pid, SIGKILL);
        while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    }
    reap_uid((uid_t)uid);
    uint32_t code = reaped == 0 ? 124 : (reaped == pid && WIFEXITED(status)) ? (uint32_t)WEXITSTATUS(status) : 1;
    return lean_io_result_mk_ok(lean_box_uint32(code));
}

/* ct_random_hex : UInt32 -> IO String
 * `nbytes` bytes from the kernel's random generator, as lowercase hex. */
LEAN_EXPORT lean_obj_res ct_random_hex(uint32_t nbytes, lean_obj_arg world) {
    unsigned char raw[64];
    char hex[2 * sizeof(raw) + 1];
    if (nbytes > sizeof(raw) || getentropy(raw, nbytes) != 0) {
        return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("no random bytes")));
    }
    for (uint32_t i = 0; i < nbytes; i++) snprintf(hex + 2 * i, 3, "%02x", raw[i]);
    hex[2 * nbytes] = '\0';
    return lean_io_result_mk_ok(lean_mk_string(hex));
}

static void put_be64(unsigned char out[8], uint64_t v) {
    for (int i = 7; i >= 0; i--) { out[i] = (unsigned char)(v & 0xff); v >>= 8; }
}

/* What the manager writes to a child's stdin: frame 0 is `head`, then one frame per file. A frame is an
 * 8-byte big-endian length and that many bytes. A file that cannot be opened is an empty frame. */
typedef struct {
    const char *head;
    size_t head_len;
    b_lean_obj_arg files;
    size_t file_idx;
    int fd;
    uint64_t left;
    int phase; /* 0 head length, 1 head, 2 file length, 3 file bytes */
    unsigned char len8[8];
    char chunk[65536];
    const char *buf;
    size_t len, off;
} ChildInput;

/* Loads the next bytes to write. Returns 0 when the input is complete and -1 when a file came up short. */
static int child_input_next(ChildInput *in) {
    for (;;) {
        in->off = 0;
        if (in->phase == 0) {
            put_be64(in->len8, in->head_len);
            in->buf = (const char *)in->len8; in->len = 8; in->phase = 1;
            return 1;
        }
        if (in->phase == 1) {
            in->buf = in->head; in->len = in->head_len; in->phase = 2;
            if (in->len > 0) return 1;
        } else if (in->phase == 2) {
            if (in->file_idx == lean_array_size(in->files)) return 0;
            struct stat st;
            in->fd = open(lean_string_cstr(lean_array_get_core(in->files, in->file_idx)), O_RDONLY | O_NOFOLLOW);
            in->left = (in->fd >= 0 && fstat(in->fd, &st) == 0 && S_ISREG(st.st_mode)) ? (uint64_t)st.st_size : 0;
            put_be64(in->len8, in->left);
            in->buf = (const char *)in->len8; in->len = 8; in->phase = 3;
            return 1;
        } else if (in->left == 0) {
            if (in->fd >= 0) close(in->fd);
            in->fd = -1; in->file_idx++; in->phase = 2;
        } else {
            size_t want = in->left < sizeof(in->chunk) ? (size_t)in->left : sizeof(in->chunk);
            ssize_t n = read(in->fd, in->chunk, want);
            if (n <= 0) return -1;
            in->buf = in->chunk; in->len = (size_t)n; in->left -= (uint64_t)n;
            return 1;
        }
    }
}

#define MAX_HEAD_BYTES ((uint64_t)1 << 30)
#define MAX_RAW_BYTES ((uint64_t)1 << 20)

/* What the manager does with a child's stdout. Framed: frame 0 is kept in memory as the head and frame
 * j >= 1 goes to the file `<prefix><j-1>.bin`. Raw: at most MAX_RAW_BYTES go to the file `prefix`. */
typedef struct {
    int raw;
    const char *prefix;
    unsigned char len8[8];
    size_t len8_have;
    uint64_t left;
    size_t index;
    char *head;
    size_t head_len;
    int fd;
    uint64_t raw_written;
    int bad;
} ChildOutput;

static void child_output_end_frame(ChildOutput *out) {
    if (out->fd >= 0) close(out->fd);
    out->fd = -1; out->len8_have = 0; out->index++;
}

static void child_output_take(ChildOutput *out, const char *p, size_t n) {
    if (out->raw) {
        size_t keep = out->raw_written + n > MAX_RAW_BYTES ? (size_t)(MAX_RAW_BYTES - out->raw_written) : n;
        if (keep > 0 && out->fd >= 0 && write(out->fd, p, keep) != (ssize_t)keep) out->bad = 1;
        out->raw_written += keep;
        return;
    }
    while (n > 0 && !out->bad) {
        if (out->len8_have < 8) {
            out->len8[out->len8_have++] = (unsigned char)*p++; n--;
            if (out->len8_have < 8) continue;
            out->left = 0;
            for (int i = 0; i < 8; i++) out->left = (out->left << 8) | out->len8[i];
            if (out->index == 0) {
                out->head = out->left <= MAX_HEAD_BYTES ? (char *)malloc((size_t)out->left + 1) : NULL;
                if (!out->head) out->bad = 1;
            } else {
                char path[4096];
                int len = snprintf(path, sizeof(path), "%s%zu.bin", out->prefix, out->index - 1);
                out->fd = len < (int)sizeof(path) ? open(path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0600) : -1;
                if (out->fd < 0) out->bad = 1;
            }
            if (out->left == 0 && !out->bad) child_output_end_frame(out);
            continue;
        }
        size_t take = out->left < n ? (size_t)out->left : n;
        if (out->index == 0) {
            memcpy(out->head + out->head_len, p, take);
            out->head_len += take;
        } else if (write(out->fd, p, take) != (ssize_t)take) {
            out->bad = 1;
        }
        p += take; n -= take; out->left -= take;
        if (out->left == 0) child_output_end_frame(out);
    }
}

static lean_obj_res child_result(const char *status, const char *head, size_t head_len) {
    lean_object *pair = lean_alloc_ctor(0, 2, 0);
    lean_ctor_set(pair, 0, lean_mk_string(status));
    lean_ctor_set(pair, 1, lean_mk_string_from_bytes(head ? head : "", head_len));
    return lean_io_result_mk_ok(pair);
}

/* ct_run_child : Array String -> UInt32 -> Bool -> String -> Array String -> String -> Bool -> UInt64
 *                -> IO (String × String)
 * Runs `args` (args[0] executed as given, never resolved through PATH) to completion or to the deadline
 * and returns (status, head). `status` is "ok", "exit-<n>", "signal", "timeout", "bad-output" or "io".
 * Framed mode (`raw` false): the child reads `input` and the files of `input_files` as frames on stdin,
 * keeps the manager's stderr and environment, and writes frames on stdout. The head must be ASCII.
 * Raw mode: stdin is /dev/null and the first MAX_RAW_BYTES of stdout and stderr go to the file `out_prefix`.
 * With uid 0 the child keeps the manager's uid; otherwise it enters the sandbox as `uid`. */
LEAN_EXPORT lean_obj_res ct_run_child(
    b_lean_obj_arg args, uint32_t uid, uint8_t strict, b_lean_obj_arg input, b_lean_obj_arg input_files,
    b_lean_obj_arg out_prefix, uint8_t raw, uint64_t timeout_ms, lean_obj_arg world
) {
    signal(SIGPIPE, SIG_IGN);
    char **argv = lean_array_size(args) > 0 ? lean_array_to_argv(args) : NULL;
    int to_child[2] = {-1, -1}, from_child[2] = {-1, -1};
    if (!argv || pipe(from_child) != 0 || (!raw && pipe(to_child) != 0)) {
        free_argv(argv);
        return child_result("io", NULL, 0);
    }
    static ChildInput in;
    memset(&in, 0, sizeof(in));
    in.head = lean_string_cstr(input); in.head_len = lean_string_size(input) - 1;
    in.files = input_files; in.fd = -1;
    ChildOutput out = { .raw = raw, .prefix = lean_string_cstr(out_prefix), .fd = -1 };
    if (raw) out.fd = open(out.prefix, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0600);

    pid_t pid = fork();
    if (pid == 0) {
        int stdin_fd = raw ? open("/dev/null", O_RDONLY) : to_child[0];
        if (stdin_fd < 0 || dup2(stdin_fd, 0) < 0 || dup2(from_child[1], 1) < 0 || (raw && dup2(from_child[1], 2) < 0)) {
            _exit(127);
        }
        if (uid == 0) { close_inherited_fds(); setsid(); }
        else enter_sandbox((uid_t)uid, strict);
        execv(argv[0], argv);
        _exit(127);
    }
    free_argv(argv);
    close(from_child[1]);
    if (!raw) close(to_child[0]);
    int in_fd = raw ? -1 : to_child[1], out_fd = from_child[0];
    if (pid < 0) {
        if (in_fd >= 0) close(in_fd);
        close(out_fd);
        if (out.fd >= 0) close(out.fd);
        return child_result("io", NULL, 0);
    }
    if (in_fd >= 0) fcntl(in_fd, F_SETFL, O_NONBLOCK);
    fcntl(out_fd, F_SETFL, O_NONBLOCK);

    uint64_t start = monotonic_ns();
    uint64_t deadline = timeout_ms > (UINT64_MAX - start) / 1000000ULL ? UINT64_MAX : start + timeout_ms * 1000000ULL;
    int timed_out = 0, short_input = 0, exited = 0;
    static char buf[65536];
    while (!exited) {
        uint64_t now = monotonic_ns();
        if (now >= deadline) { timed_out = 1; break; }
        if (out_fd < 0) {
            /* stdout is closed: wait for the exit without reaping, so the process group id stays reserved */
            siginfo_t info;
            info.si_pid = 0;
            if (waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) != 0 || info.si_pid == pid) exited = 1;
            else { struct timespec nap = {0, 1000000}; nanosleep(&nap, NULL); }
            continue;
        }
        struct pollfd pfds[2] = { { .fd = out_fd, .events = POLLIN }, { .fd = in_fd, .events = POLLOUT } };
        uint64_t wait_ms = (deadline - now) / 1000000ULL + 1;
        int rc = poll(pfds, in_fd >= 0 ? 2 : 1, wait_ms > 1000 ? 1000 : (int)wait_ms);
        if (rc <= 0) continue;
        if (pfds[0].revents) {
            ssize_t n = read(out_fd, buf, sizeof(buf));
            if (n > 0) child_output_take(&out, buf, (size_t)n);
            else if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) { close(out_fd); out_fd = -1; }
        }
        if (in_fd >= 0 && pfds[1].revents) {
            int more = in.off < in.len ? 1 : child_input_next(&in);
            ssize_t n = more > 0 ? write(in_fd, in.buf + in.off, in.len - in.off) : 0;
            if (n > 0) in.off += (size_t)n;
            if (more < 0) short_input = 1;
            if (more <= 0 || (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) { close(in_fd); in_fd = -1; }
        }
    }
    if (in_fd >= 0) close(in_fd);
    if (out_fd >= 0) close(out_fd);
    if (in.fd >= 0) close(in.fd);
    if (out.fd >= 0) close(out.fd);
    (void)kill(-pid, SIGKILL);
    (void)kill(pid, SIGKILL);
    int status = 0;
    (void)waitpid(pid, &status, 0);
    if (uid != 0) reap_uid((uid_t)uid);

    char code[32] = "signal";
    if (WIFEXITED(status)) snprintf(code, sizeof(code), WEXITSTATUS(status) == 0 ? "ok" : "exit-%d", WEXITSTATUS(status));
    int complete = out.raw || (out.index >= 1 && out.len8_have == 0);
    for (size_t i = 0; i < out.head_len && complete; i++) {
        if ((unsigned char)out.head[i] >= 0x80 || out.head[i] == '\0') complete = 0;
    }
    const char *result = timed_out ? "timeout" : short_input ? "io" : (out.bad || (!complete && WIFEXITED(status) && WEXITSTATUS(status) == 0)) ? "bad-output" : code;
    lean_obj_res res = child_result(result, strcmp(result, "ok") == 0 ? out.head : NULL, strcmp(result, "ok") == 0 ? out.head_len : 0);
    free(out.head);
    return res;
}

/* Worker handle packed as a Lean External object holding {pid, in_fd, out_fd, uid}. */
typedef struct {
    pid_t pid;
    int in_fd;
    int out_fd;
    uid_t uid;
    int closed;
} CtWorker;

static void ct_worker_kill_internal(CtWorker *w) {
    if (!w || w->closed) return;
    w->closed = 1;
    if (w->in_fd >= 0) { close(w->in_fd); w->in_fd = -1; }
    if (w->out_fd >= 0) { close(w->out_fd); w->out_fd = -1; }
    if (w->pid > 0) {
        (void)kill(-w->pid, SIGKILL);
        (void)kill(w->pid, SIGKILL);
        int status = 0;
        (void)waitpid(w->pid, &status, 0);
        w->pid = -1;
    }
    reap_uid(w->uid);
}

static void ct_worker_finalize(void *ptr) {
    CtWorker *w = (CtWorker *)ptr;
    ct_worker_kill_internal(w);
    free(w);
}

static void ct_worker_foreach(void *ptr, b_lean_obj_arg f) {
    (void)ptr; (void)f;
}

static lean_external_class *g_worker_class = NULL;
static lean_external_class *get_worker_class(void) {
    if (!g_worker_class) {
        g_worker_class = lean_register_external_class(ct_worker_finalize, ct_worker_foreach);
    }
    return g_worker_class;
}

/* ct_worker_spawn : Array String -> String -> UInt32 -> Bool -> IO Worker
 * `args[0]` is executed as given, never resolved through PATH. */
LEAN_EXPORT lean_obj_res ct_worker_spawn(b_lean_obj_arg args, b_lean_obj_arg cwd, uint32_t uid, uint8_t strict, lean_obj_arg world) {
    int p_in[2] = {-1, -1}, p_out[2] = {-1, -1};
    if (pipe(p_in) != 0 || pipe(p_out) != 0) {
        return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("pipe failed")));
    }
    char **argv = lean_array_to_argv(args);
    if (!argv) {
        close(p_in[0]); close(p_in[1]); close(p_out[0]); close(p_out[1]);
        return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("oom")));
    }
    const char *cwd_s = lean_string_cstr(cwd);
    const char *path_env = getenv("PATH");
    char *path_copy = path_env ? strdup(path_env) : strdup("/usr/local/bin:/usr/bin:/bin");

    pid_t pid = fork();
    if (pid < 0) {
        free_argv(argv); free(path_copy);
        close(p_in[0]); close(p_in[1]); close(p_out[0]); close(p_out[1]);
        return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("fork failed")));
    }
    if (pid == 0) {
        dup2(p_in[0], 0);
        dup2(p_out[1], 1);
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) { dup2(devnull, 2); close(devnull); }
        close(p_in[0]); close(p_in[1]); close(p_out[0]); close(p_out[1]);
        if (cwd_s[0] != '\0') (void)chdir(cwd_s);
        /* Minimal sanitized environment */
        extern char **environ;
        char *clean_env[3];
        char path_kv[2048];
        snprintf(path_kv, sizeof(path_kv), "PATH=%s", path_copy);
        clean_env[0] = path_kv;
        clean_env[1] = "HOME=/tmp";
        clean_env[2] = NULL;
        environ = clean_env;
        enter_sandbox((uid_t)uid, strict);
        execv(argv[0], argv);
        _exit(127);
    }
    free_argv(argv);
    free(path_copy);
    close(p_in[0]);
    close(p_out[1]);
    fcntl(p_in[1], F_SETFL, O_NONBLOCK);
    fcntl(p_out[0], F_SETFL, O_NONBLOCK);

    CtWorker *w = (CtWorker *)calloc(1, sizeof(CtWorker));
    w->pid = pid;
    w->in_fd = p_in[1];
    w->out_fd = p_out[0];
    w->uid = (uid_t)uid;
    w->closed = 0;
    return lean_io_result_mk_ok(lean_alloc_external(get_worker_class(), w));
}

/* ct_worker_write : Worker -> String -> UInt32 -> IO Bool (timeout in ms) */
LEAN_EXPORT lean_obj_res ct_worker_write(b_lean_obj_arg wobj, b_lean_obj_arg data, uint32_t timeout_ms, lean_obj_arg world) {
    signal(SIGPIPE, SIG_IGN);
    CtWorker *w = (CtWorker *)lean_get_external_data(wobj);
    if (!w || w->closed || w->in_fd < 0) return lean_io_result_mk_ok(lean_box(0));
    const char *buf = lean_string_cstr(data);
    size_t len = lean_string_size(data) - 1;
    size_t off = 0;
    uint64_t deadline = monotonic_ns() + (uint64_t)timeout_ms * 1000000ULL;

    while (off < len) {
        uint64_t now = monotonic_ns();
        if (now >= deadline) return lean_io_result_mk_ok(lean_box(0));
        int wait_ms = (int)((deadline - now) / 1000000ULL) + 1;
        struct pollfd pfd = { .fd = w->in_fd, .events = POLLOUT, .revents = 0 };
        int rc = poll(&pfd, 1, wait_ms);
        if (rc <= 0) {
            if (rc < 0 && errno == EINTR) continue;
            return lean_io_result_mk_ok(lean_box(0));
        }
        ssize_t n = write(w->in_fd, buf + off, len - off);
        if (n > 0) {
            off += (size_t)n;
        } else if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
            continue;
        } else {
            return lean_io_result_mk_ok(lean_box(0));
        }
    }
    return lean_io_result_mk_ok(lean_box(1));
}

/* ct_worker_read_frame : Worker -> UInt32 -> UInt32 -> UInt8 -> IO (Prod String String)
 * Reads through the first '\n', bounded by max_bytes. Returns (status, frame) where
 * status is "frame", "eof", "limit", or "timeout". */
LEAN_EXPORT lean_obj_res ct_worker_read_frame(
    b_lean_obj_arg wobj, uint32_t max_bytes, uint32_t timeout_ms, uint8_t one_byte, lean_obj_arg world
) {
    CtWorker *w = (CtWorker *)lean_get_external_data(wobj);
    size_t cap = max_bytes > 4096 ? 4096 : (size_t)max_bytes;
    char *buf = (char *)calloc(cap + 1, 1);
    size_t len = 0;
    const char *status = "eof";

    if (w && !w->closed && w->out_fd >= 0) {
        uint64_t deadline = monotonic_ns() + (uint64_t)timeout_ms * 1000000ULL;
        while (1) {
            if (len >= cap) { status = "limit"; break; }
            uint64_t now = monotonic_ns();
            if (now >= deadline) { status = "timeout"; break; }
            int wait_ms = (int)((deadline - now) / 1000000ULL) + 1;
            struct pollfd pfd = { .fd = w->out_fd, .events = POLLIN, .revents = 0 };
            int rc = poll(&pfd, 1, wait_ms);
            if (rc < 0 && errno == EINTR) continue;
            if (rc <= 0) { status = "timeout"; break; }
            size_t want = one_byte ? 1 : (cap - len);
            ssize_t n = read(w->out_fd, buf + len, want);
            if (n == 0) { status = "eof"; break; }
            if (n < 0) {
                if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) continue;
                status = "eof"; break;
            }
            len += (size_t)n;
            char *nl = (char *)memchr(buf, '\n', len);
            if (nl) {
                len = (size_t)(nl - buf) + 1;
                status = "frame";
                break;
            }
        }
    }
    lean_object *s_status = lean_mk_string(status);
    lean_object *s_frame = lean_mk_string_from_bytes(buf, len);
    free(buf);
    lean_object *pair = lean_alloc_ctor(0, 2, 0);
    lean_ctor_set(pair, 0, s_status);
    lean_ctor_set(pair, 1, s_frame);
    return lean_io_result_mk_ok(pair);
}

/* Reads exactly `want` bytes from the worker before `deadline`. Returns NULL on success, else the failure. */
static const char *read_exact(CtWorker *w, char *buf, size_t want, uint64_t deadline) {
    size_t len = 0;
    while (len < want) {
        uint64_t now = monotonic_ns();
        if (now >= deadline) return "timeout";
        struct pollfd pfd = { .fd = w->out_fd, .events = POLLIN, .revents = 0 };
        int rc = poll(&pfd, 1, (int)((deadline - now) / 1000000ULL) + 1);
        if (rc < 0 && errno == EINTR) continue;
        if (rc <= 0) return "timeout";
        ssize_t n = read(w->out_fd, buf + len, want - len);
        if (n == 0) return "eof";
        if (n < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) continue;
            return "eof";
        }
        len += (size_t)n;
    }
    return NULL;
}

/* ct_worker_reveal : Worker -> String -> UInt64 -> UInt32 -> IO String
 * Reads the reveal (8-byte big-endian length, then that many bytes) into the file `path`, which it
 * truncates first. Returns "ok", or "limit" (longer than max_bytes), "timeout", "eof" or "io". */
LEAN_EXPORT lean_obj_res ct_worker_reveal(
    b_lean_obj_arg wobj, b_lean_obj_arg path, uint64_t max_bytes, uint32_t timeout_ms, lean_obj_arg world
) {
    CtWorker *w = (CtWorker *)lean_get_external_data(wobj);
    const char *status = "eof";
    int fd = open(lean_string_cstr(path), O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0600);
    if (fd < 0) {
        status = "io";
    } else if (w && !w->closed && w->out_fd >= 0) {
        uint64_t deadline = monotonic_ns() + (uint64_t)timeout_ms * 1000000ULL;
        unsigned char head[8];
        static char chunk[65536];
        uint64_t left = 0;
        status = read_exact(w, (char *)head, sizeof(head), deadline);
        for (size_t i = 0; i < sizeof(head); i++) left = (left << 8) | head[i];
        if (!status && left > max_bytes) status = "limit";
        while (!status && left > 0) {
            size_t want = left < sizeof(chunk) ? (size_t)left : sizeof(chunk);
            status = read_exact(w, chunk, want, deadline);
            if (!status && write(fd, chunk, want) != (ssize_t)want) status = "io";
            left -= want;
        }
        if (!status) status = "ok";
    }
    if (fd >= 0) close(fd);
    return lean_io_result_mk_ok(lean_mk_string(status));
}

/* ct_worker_kill : Worker -> IO Unit */
LEAN_EXPORT lean_obj_res ct_worker_kill(b_lean_obj_arg wobj, lean_obj_arg world) {
    CtWorker *w = (CtWorker *)lean_get_external_data(wobj);
    ct_worker_kill_internal(w);
    return lean_io_result_mk_ok(lean_box(0));
}
