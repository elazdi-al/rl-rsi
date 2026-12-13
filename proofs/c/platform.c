/* Minimal POSIX platform shim statically linked into the Lean `timing-verifier` native binary.
 * Provides:
 *   - candidate clock readings (CLOCK_BOOTTIME, which counts suspend) and the measured granularity of
 *     the candidate and reference clocks
 *   - the isolation precondition check (Linux, root, root-only log directory, verified privilege drop,
 *     effective seccomp filter)
 *   - sandboxed subprocess execution (no inherited descriptors, setsid + setgroups([]) + setgid + setuid,
 *     no-new-privileges, seccomp envelope), every child with the environment the manager constructs and a
 *     private working directory that is removed after it
 *   - the file-system view (Landlock): no process, system or control-group state, writes only under /tmp
 *     and /dev, with a probe that it holds
 *   - the check that the sandbox account can replace nothing a trusted process loads
 *   - unprivileged process-group/user reaping (kill(-1, SIGKILL) as nobody)
 *   - directory permission locking (chmod 0700)
 *   - non-blocking pipe I/O with deadlines, bounded newline framing, and a bounded reveal to a file
 *   - one runner for every other child: framed input from the manager, framed output, a deadline
 *   - random bytes for the per-trial nonce
 */

#define _GNU_SOURCE
#include <errno.h>
#include <dirent.h>
#include <fcntl.h>
#include <ftw.h>
#include <grp.h>
#include <limits.h>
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

/* Landlock (Linux 5.13) by number and bit, so the build needs no recent kernel headers. Only the
 * file-system rights of ABI 1 to 3 are handled: device ioctls and local sockets stay as they are. */
#define LL_CREATE_RULESET 444
#define LL_ADD_RULE 445
#define LL_RESTRICT_SELF 446
#define LL_EXECUTE (1ULL << 0)
#define LL_WRITE_FILE (1ULL << 1)
#define LL_READ_FILE (1ULL << 2)
#define LL_READ_DIR (1ULL << 3)
#define LL_TRUNCATE (1ULL << 14)
#define LL_READ (LL_EXECUTE | LL_READ_FILE | LL_READ_DIR)
#define LL_ALL(abi) (((1ULL << 13) - 1) | ((abi) >= 2 ? 1ULL << 13 : 0) | ((abi) >= 3 ? LL_TRUNCATE : 0))

static long landlock_abi(void) {
    return syscall(LL_CREATE_RULESET, NULL, 0, 1);
}

/* Grants `rights` on `path` and everything beneath it. A path that does not exist grants nothing. */
static int landlock_allow(int ruleset, const char *path, uint64_t rights) {
    int fd = open(path, O_PATH | O_CLOEXEC);
    if (fd < 0) return 0;
    struct stat st;
    if (fstat(fd, &st) == 0 && !S_ISDIR(st.st_mode)) rights &= LL_EXECUTE | LL_WRITE_FILE | LL_READ_FILE | LL_TRUNCATE;
    struct { uint64_t allowed_access; int32_t parent_fd; } __attribute__((packed)) rule = { rights, fd };
    int rc = rights ? (int)syscall(LL_ADD_RULE, ruleset, 1, &rule, 0) : 0;
    close(fd);
    return rc;
}

/* The file-system view of every process that runs task code, reference or submitted: it reads and executes
 * everything outside /proc, /sys and /dev, reads and writes the files of /dev, has every right under /tmp
 * (which holds its private directory) and /dev/shm, and reads its own /proc entry. It sees no other process,
 * no system state and no control group. 0 iff the view is in force. */
static int restrict_view(void) {
    long abi = landlock_abi();
    if (abi < 1) return -1;
    struct { uint64_t handled_access_fs; } attr = { LL_ALL(abi) };
    int ruleset = (int)syscall(LL_CREATE_RULESET, &attr, sizeof(attr), 0);
    DIR *root = opendir("/");
    if (ruleset < 0 || !root) return -1;
    int bad = 0;
    for (struct dirent *e; (e = readdir(root)) != NULL;) {
        char path[sizeof(e->d_name) + 2];
        const char *hidden[] = { ".", "..", "proc", "sys", "dev", "tmp" };
        int skip = 0;
        for (size_t i = 0; i < sizeof(hidden) / sizeof(hidden[0]); i++) skip |= strcmp(e->d_name, hidden[i]) == 0;
        if (skip) continue;
        snprintf(path, sizeof(path), "/%s", e->d_name);
        bad |= landlock_allow(ruleset, path, LL_READ) != 0;
    }
    closedir(root);
    char own[32];
    snprintf(own, sizeof(own), "/proc/%d", (int)getpid());
    bad |= landlock_allow(ruleset, "/dev", LL_READ_FILE | LL_WRITE_FILE | LL_READ_DIR) != 0;
    bad |= landlock_allow(ruleset, "/dev/shm", LL_ALL(abi)) != 0;
    bad |= landlock_allow(ruleset, "/tmp", LL_ALL(abi)) != 0;
    bad |= landlock_allow(ruleset, own, LL_READ_FILE | LL_READ_DIR) != 0;
    bad |= prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 || syscall(LL_RESTRICT_SELF, ruleset, 0) != 0;
    close(ruleset);
    return bad ? -1 : 0;
}

static int opens(const char *path) {
    int fd = open(path, O_RDONLY);
    if (fd >= 0) close(fd);
    return fd >= 0;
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

/* UINT64_MAX stands for a read that failed. A deadline has then passed, a step from or to it is never the
 * smallest, and the reading handed to Lean raises instead of returning a number. */
static uint64_t clock_ns(clockid_t id) {
    struct timespec ts;
    if (clock_gettime(id, &ts) != 0) return UINT64_MAX;
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

/* The time left until `deadline` as a poll timeout: a wait above INT_MAX ms would turn negative and never end. */
static int poll_wait_ms(uint64_t deadline, uint64_t now) {
    uint64_t ms = (deadline - now) / 1000000ULL + 1;
    return ms > (uint64_t)INT_MAX ? INT_MAX : (int)ms;
}

/* Bytes from a child become a Lean string only if every one is ASCII. */
static int all_ascii(const char *p, size_t n) {
    for (size_t i = 0; i < n; i++) if ((unsigned char)p[i] >= 0x80) return 0;
    return 1;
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
#define EXIT_VIEW_REFUSED 124

/* A child keeps stdin, stdout and stderr only, so no descriptor of the manager (or of whatever launched
 * the manager) reaches untrusted code. */
static void close_inherited_fds(void) {
#if defined(__linux__) && defined(__NR_close_range)
    if (syscall(__NR_close_range, 3U, ~0U, 0U) == 0) return;
#endif
    DIR *dir = opendir("/dev/fd");
    if (dir) {
        struct dirent *entry;
        while ((entry = readdir(dir)) != NULL) {
            /* Parsed by hand: the C library the toolchain links against lacks the symbol atoi resolves to. */
            int fd = 0;
            for (const char *digit = entry->d_name; *digit >= '0' && *digit <= '9'; digit++) fd = fd * 10 + (*digit - '0');
            if (fd >= 3 && fd != dirfd(dir)) close(fd);
        }
        closedir(dir);
        return;
    }
    long max = sysconf(_SC_OPEN_MAX);
    for (long fd = 3; fd < max; fd++) close((int)fd);
}

/* Runs in a forked child before exec. With `strict` every step must succeed and the drop is verified
 * (the uid is `uid` and root cannot be regained); otherwise the child exits. Without `strict` (isolation
 * already recorded as absent) the steps are best effort so development runs still execute. With `view`
 * the file-system view must come into force, or the child exits: the manager asks for it only where its
 * probe saw it hold. The CPU set is inherited from the manager, and the filter denies changing it. */
static void enter_sandbox(uid_t uid, int strict, int view) {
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
    if (view && restrict_view() != 0) _exit(EXIT_VIEW_REFUSED);
    if (install_seccomp_filter() != 0 && strict) _exit(EXIT_SECCOMP_REFUSED);
#else
    if (view) _exit(EXIT_VIEW_REFUSED);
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
            enter_sandbox((uid_t)uid, 1, 0);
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

/* ct_filesystem_view : UInt32 -> IO String
 * "restricted" iff a probe child that enters the sandbox with the file-system view can open neither the
 * system-wide counters, nor its parent's process entry, nor /sys. "unavailable" when the kernel offers no
 * Landlock; any other result names what failed. */
LEAN_EXPORT lean_obj_res ct_filesystem_view(uint32_t uid, lean_obj_arg world) {
    const char *view = "unavailable";
#ifdef __linux__
    pid_t pid = fork();
    if (pid == 0) {
        if (landlock_abi() < 1) _exit(1);
        char parent[32];
        snprintf(parent, sizeof(parent), "/proc/%d/stat", (int)getppid());
        enter_sandbox((uid_t)uid, 0, 1);
        _exit(opens("/proc/stat") || opens(parent) || opens("/sys") ? 2 : 0);
    }
    int status = 0;
    if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status)) view = "probe-failed";
    else if (WEXITSTATUS(status) == 0) view = "restricted";
    else if (WEXITSTATUS(status) == EXIT_VIEW_REFUSED) view = "refused";
    else if (WEXITSTATUS(status) != 1) view = "ineffective";
#else
    (void)uid;
#endif
    return lean_io_result_mk_ok(lean_mk_string(view));
}

/* 1 iff the account `uid` could replace what trusted code finds at `path`: it owns or may write the entry
 * or a directory above it. A writable directory above is accepted when it is sticky and neither it nor the
 * entry below it belongs to the account, which is how /tmp protects another account's entries. On return
 * `path` is cut down to the offending entry. */
static int replaceable(char *path, uid_t uid) {
    struct stat st, below;
    int have_below = 0;
    for (;;) {
        if (lstat(path, &st) != 0) {
            have_below = 0;
        } else {
            int sticky = have_below && S_ISDIR(st.st_mode) && (st.st_mode & S_ISVTX) && below.st_uid != uid;
            if (st.st_uid == uid || (access(path, W_OK) == 0 && !sticky)) return 1;
            below = st;
            have_below = 1;
        }
        char *slash = strrchr(path, '/');
        if (!slash || path[1] == '\0') return 0;
        if (slash == path) path[1] = '\0';
        else *slash = '\0';
    }
}

/* ct_write_probe : Array String -> UInt32 -> IO String
 * Checks, in a child that has dropped to the sandbox account, that the account can replace none of `paths`
 * (see `replaceable`). Returns "" or the first entry it could replace. Without root there is no account to
 * drop to and the result is "". */
LEAN_EXPORT lean_obj_res ct_write_probe(b_lean_obj_arg paths, uint32_t uid, lean_obj_arg world) {
    static char found[4096];
    found[0] = '\0';
    int report[2];
    if (geteuid() != 0 || pipe(report) != 0) return lean_io_result_mk_ok(lean_mk_string(""));
    pid_t pid = fork();
    if (pid == 0) {
        if (setgroups(0, NULL) != 0 || setgid((gid_t)uid) != 0 || setuid((uid_t)uid) != 0) _exit(EXIT_DROP_FAILED);
        for (size_t i = 0; i < lean_array_size(paths); i++) {
            static char path[4096];
            snprintf(path, sizeof(path), "%s", lean_string_cstr(lean_array_get_core(paths, i)));
            if (replaceable(path, (uid_t)uid)) {
                (void)!write(report[1], path, strlen(path));
                _exit(1);
            }
        }
        _exit(0);
    }
    close(report[1]);
    ssize_t n = pid > 0 ? read(report[0], found, sizeof(found) - 1) : -1;
    close(report[0]);
    int status = 0;
    if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status) || WEXITSTATUS(status) > 1 || n < 0) {
        return lean_io_result_mk_ok(lean_mk_string("probe-failed"));
    }
    found[n] = '\0';
    return lean_io_result_mk_ok(lean_mk_string(found));
}

/* ct_clock_boottime_ns : IO UInt64 */
LEAN_EXPORT lean_obj_res ct_clock_boottime_ns(lean_obj_arg world) {
    uint64_t now = monotonic_ns();
    if (now == UINT64_MAX) return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("clock read failed")));
    return lean_io_result_mk_ok(lean_box_uint64(now));
}

/* ct_cpu_set : IO String
 * The CPUs the calling thread may run on, from sched_getaffinity, in the kernel's list format ("0-3,8").
 * The calling thread is the one that starts every child, so this is the set they inherit. The status file
 * under /proc shows the set of the thread-group leader, and not every platform lets a process read it. */
LEAN_EXPORT lean_obj_res ct_cpu_set(lean_obj_arg world) {
    char text[8192] = "";
#ifdef __linux__
    cpu_set_t set;
    if (sched_getaffinity(0, sizeof(set), &set) == 0) {
        size_t at = 0;
        for (int cpu = 0; cpu < CPU_SETSIZE && at < sizeof(text) - 32; cpu++) {
            if (!CPU_ISSET(cpu, &set)) continue;
            int last = cpu;
            while (last + 1 < CPU_SETSIZE && CPU_ISSET(last + 1, &set)) last++;
            at += (size_t)snprintf(text + at, sizeof(text) - at, "%s%d", at ? "," : "", cpu);
            if (last > cpu) at += (size_t)snprintf(text + at, sizeof(text) - at, "-%d", last);
            cpu = last;
        }
    }
#endif
    return lean_io_result_mk_ok(lean_mk_string(text[0] ? text : "unreadable"));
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

/* The whole environment of a child: the manager's list, then HOME and TMPDIR naming `home`. No child
 * inherits a variable from whatever launched the manager, so the reference runs and the workers cannot
 * differ in one. Built before the fork. */
static char **child_env(b_lean_obj_arg env, const char *home) {
    size_t n = lean_array_size(env);
    char **envp = (char **)calloc(n + 3, sizeof(char *));
    if (!envp) return NULL;
    for (size_t i = 0; i < n; i++) envp[i] = strdup(lean_string_cstr(lean_array_get_core(env, i)));
    if (asprintf(&envp[n], "HOME=%s", home) < 0 || asprintf(&envp[n + 1], "TMPDIR=%s", home) < 0) {
        free_argv(envp);
        return NULL;
    }
    return envp;
}

/* A fresh directory under /tmp for one child: its working directory, HOME and TMPDIR. It belongs to the
 * child's account, no other account can enter it, and it is removed once the child is reaped, so a trial
 * leaves nothing there for the next one. */
static int make_private_dir(char path[32], uid_t uid) {
    strcpy(path, "/tmp/ct-XXXXXX");
    if (!mkdtemp(path)) return -1;
    if (geteuid() == 0 && uid != 0 && chown(path, uid, (gid_t)uid) != 0) { rmdir(path); return -1; }
    return 0;
}

static int remove_entry(const char *path, const struct stat *st, int type, struct FTW *ftw) {
    (void)st; (void)type; (void)ftw;
    (void)remove(path);
    return 0;
}

/* Called once every process of the owner is dead, so the tree no longer changes. Links are not followed. */
static void remove_private_dir(const char *path) {
    if (path[0]) (void)nftw(path, remove_entry, 32, FTW_DEPTH | FTW_PHYS | FTW_MOUNT);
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
    int text = !head || all_ascii(head, head_len);
    lean_ctor_set(pair, 0, lean_mk_string(text ? status : "bad-output"));
    lean_ctor_set(pair, 1, lean_mk_string_from_bytes(head && text ? head : "", head && text ? head_len : 0));
    return lean_io_result_mk_ok(pair);
}

/* ct_run_child : Array String -> Array String -> UInt32 -> Bool -> Bool -> String -> Array String -> String
 *                -> UInt8 -> UInt64 -> IO (String × String)
 * Runs `args` (args[0] executed as given, never resolved through PATH) to completion or to the deadline
 * and returns (status, head). `status` is "ok", "exit-<n>", "signal", "timeout", "bad-output" or "io".
 * The child's environment is `env` with HOME and TMPDIR, which name its private working directory. With
 * `view` it runs under the file-system view.
 * Framed mode (`raw` 0): the child reads `input` and the files of `input_files` as frames on stdin, keeps
 * the manager's stderr, and writes frames on stdout. The head must be ASCII.
 * Raw mode: stdin is /dev/null, the first MAX_RAW_BYTES of stdout go to the file `out_prefix`, with stderr
 * when `raw` is 1 (with `raw` 2 stderr stays the manager's), and the child is complete when it exits
 * itself: whatever it left running, even holding its output, is killed and no longer read.
 * With uid 0 the child keeps the manager's uid; otherwise it enters the sandbox as `uid`. */
LEAN_EXPORT lean_obj_res ct_run_child(
    b_lean_obj_arg args, b_lean_obj_arg env, uint32_t uid, uint8_t strict, uint8_t view, b_lean_obj_arg input,
    b_lean_obj_arg input_files, b_lean_obj_arg out_prefix, uint8_t raw, uint64_t timeout_ms, lean_obj_arg world
) {
    signal(SIGPIPE, SIG_IGN);
    char home[32] = "";
    char **argv = lean_array_size(args) > 0 ? lean_array_to_argv(args) : NULL;
    char **envp = make_private_dir(home, (uid_t)uid) == 0 ? child_env(env, home) : NULL;
    int to_child[2] = {-1, -1}, from_child[2] = {-1, -1};
    if (!argv || !envp || pipe(from_child) != 0 || (!raw && pipe(to_child) != 0)) {
        free_argv(argv);
        free_argv(envp);
        remove_private_dir(home);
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
        if (stdin_fd < 0 || dup2(stdin_fd, 0) < 0 || dup2(from_child[1], 1) < 0 || (raw == 1 && dup2(from_child[1], 2) < 0)) {
            _exit(127);
        }
        if (chdir(home) != 0) _exit(127);
        if (uid == 0) {
            close_inherited_fds();
            setsid();
#ifdef __linux__
            if (view && restrict_view() != 0) _exit(EXIT_VIEW_REFUSED);
#endif
        } else {
            enter_sandbox((uid_t)uid, strict, view);
        }
        execve(argv[0], argv, envp);
        _exit(127);
    }
    free_argv(argv);
    free_argv(envp);
    close(from_child[1]);
    if (!raw) close(to_child[0]);
    int in_fd = raw ? -1 : to_child[1], out_fd = from_child[0];
    if (pid < 0) {
        if (in_fd >= 0) close(in_fd);
        close(out_fd);
        if (out.fd >= 0) close(out.fd);
        remove_private_dir(home);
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
        if (raw || out_fd < 0) {
            /* The exit is observed without reaping, so the process group id stays reserved. */
            siginfo_t info;
            info.si_pid = 0;
            if (waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) != 0 || info.si_pid == pid) exited = 1;
        }
        if (exited && raw) {
            /* A process the child left behind may hold the pipe open: it is killed, and only what is
             * already in the pipe is still read. */
            (void)kill(-pid, SIGKILL);
            ssize_t n;
            while (out_fd >= 0 && out.raw_written < MAX_RAW_BYTES && (n = read(out_fd, buf, sizeof(buf))) > 0) {
                child_output_take(&out, buf, (size_t)n);
            }
        }
        if (exited) break;
        if (out_fd < 0) {
            struct timespec nap = {0, 1000000};
            nanosleep(&nap, NULL);
            continue;
        }
        struct pollfd pfds[2] = { { .fd = out_fd, .events = POLLIN }, { .fd = in_fd, .events = POLLOUT } };
        uint64_t wait_ms = (deadline - now) / 1000000ULL + 1, slice_ms = raw ? 10 : 1000;
        int rc = poll(pfds, in_fd >= 0 ? 2 : 1, wait_ms > slice_ms ? (int)slice_ms : (int)wait_ms);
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
    remove_private_dir(home);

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
    char home[32];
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
    remove_private_dir(w->home);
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

/* ct_worker_spawn : Array String -> Array String -> UInt32 -> Bool -> Bool -> IO Worker
 * `args[0]` is executed as given, never resolved through PATH. The worker's environment is `env` with HOME
 * and TMPDIR, the same as every other child's. They name its private working directory, which is removed
 * when the worker is killed. With `view` it runs under the file-system view. */
LEAN_EXPORT lean_obj_res ct_worker_spawn(
    b_lean_obj_arg args, b_lean_obj_arg env, uint32_t uid, uint8_t strict, uint8_t view, lean_obj_arg world
) {
    int p_in[2] = {-1, -1}, p_out[2] = {-1, -1};
    if (pipe(p_in) != 0 || pipe(p_out) != 0) {
        return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("pipe failed")));
    }
    char home[32] = "";
    char **argv = lean_array_to_argv(args);
    char **envp = make_private_dir(home, (uid_t)uid) == 0 ? child_env(env, home) : NULL;
    pid_t pid = argv && envp ? fork() : -1;
    if (pid < 0) {
        free_argv(argv); free_argv(envp);
        remove_private_dir(home);
        close(p_in[0]); close(p_in[1]); close(p_out[0]); close(p_out[1]);
        return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("worker could not be started")));
    }
    if (pid == 0) {
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull < 0 || dup2(p_in[0], 0) < 0 || dup2(p_out[1], 1) < 0 || dup2(devnull, 2) < 0) _exit(127);
        close(devnull);
        close(p_in[0]); close(p_in[1]); close(p_out[0]); close(p_out[1]);
        if (chdir(home) != 0) _exit(127);
        enter_sandbox((uid_t)uid, strict, view);
        execve(argv[0], argv, envp);
        _exit(127);
    }
    free_argv(argv);
    free_argv(envp);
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
    strcpy(w->home, home);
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
        struct pollfd pfd = { .fd = w->in_fd, .events = POLLOUT, .revents = 0 };
        int rc = poll(&pfd, 1, poll_wait_ms(deadline, now));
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
 * status is "frame", "eof", "limit", "timeout", or "bytes" for a frame with a byte outside ASCII, whose
 * text is then withheld. */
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
            struct pollfd pfd = { .fd = w->out_fd, .events = POLLIN, .revents = 0 };
            int rc = poll(&pfd, 1, poll_wait_ms(deadline, now));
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
    if (!all_ascii(buf, len)) { status = "bytes"; len = 0; }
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
        int rc = poll(&pfd, 1, poll_wait_ms(deadline, now));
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
