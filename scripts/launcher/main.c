#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

static const char *DEFAULT_DOCS = ".";

static void write_result(const char *path, const char *msg) {
    if (!path || !*path) return;
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return;
    (void)write(fd, msg, strlen(msg));
    close(fd);
}

static int wait_child(pid_t pid) {
    int status = 0;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno == EINTR) continue;
        return 1;
    }
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
}

static int probe_docs(const char *dir, const char *result_file) {
    DIR *d = opendir(dir);
    char buf[512];
    if (!d) {
        int err = errno;
        snprintf(buf, sizeof(buf), "ERR errno=%d %s\n", err, strerror(err));
        fputs(buf, stderr);
        write_result(result_file, buf);
        return 1;
    }
    int count = 0;
    while (readdir(d) != NULL) count++;
    closedir(d);
    snprintf(buf, sizeof(buf), "OK entries=%d\n", count);
    fputs(buf, stdout);
    write_result(result_file, buf);
    return 0;
}

static int spawn_and_wait(const char *exe, char *const argv[], int log_fd) {
    posix_spawn_file_actions_t actions;
    if (posix_spawn_file_actions_init(&actions) != 0) return 1;
    if (log_fd >= 0) {
        posix_spawn_file_actions_adddup2(&actions, log_fd, STDOUT_FILENO);
        posix_spawn_file_actions_adddup2(&actions, log_fd, STDERR_FILENO);
        if (log_fd != STDOUT_FILENO && log_fd != STDERR_FILENO) {
            posix_spawn_file_actions_addclose(&actions, log_fd);
        }
    }
    pid_t pid = 0;
    int rc = posix_spawn(&pid, exe, &actions, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&actions);
    if (rc != 0) {
        fprintf(stderr, "posix_spawn(%s) failed: %s\n", exe, strerror(rc));
        return 1;
    }
    return wait_child(pid);
}

int main(int argc, char **argv) {
    if (argc >= 2 && strcmp(argv[1], "--probe-docs") == 0) {
        const char *dir = (argc >= 3 && argv[2][0]) ? argv[2] : DEFAULT_DOCS;
        const char *out = (argc >= 4) ? argv[3] : NULL;
        return probe_docs(dir, out);
    }
    if (argc >= 2 && strcmp(argv[1], "--probe-child") == 0) {
        const char *dir = (argc >= 3 && argv[2][0]) ? argv[2] : DEFAULT_DOCS;
        const char *out = (argc >= 4) ? argv[3] : NULL;
        int out_fd = -1;
        if (out && *out) {
            out_fd = open(out, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        }
        char *child_argv[] = {
            "/usr/bin/python3",
            "-c",
            "import os, sys; entries = os.listdir(sys.argv[1]); print(f'CHILD_OK entries={len(entries)}')",
            (char *)dir,
            NULL,
        };
        int rc = spawn_and_wait("/usr/bin/python3", child_argv, out_fd);
        if (out_fd >= 0) close(out_fd);
        return rc;
    }

    if (argc != 3 || strcmp(argv[1], "--repo") != 0 || argv[2][0] != '/') {
        fprintf(stderr, "usage: AgentMemoryLauncher --repo ABSOLUTE_RUNTIME_DIR\n");
        return 2;
    }
    const char *repo = argv[2];

    if (chdir(repo) != 0) {
        fprintf(stderr, "chdir(%s) failed: %s\n", repo, strerror(errno));
        return 1;
    }

    char log_path[PATH_MAX];
    char script_path[PATH_MAX];
    if (snprintf(log_path, sizeof(log_path), "%s/logs/incremental.log", repo) >= (int)sizeof(log_path) ||
        snprintf(script_path, sizeof(script_path), "%s/scripts/daily-sync.sh", repo) >= (int)sizeof(script_path)) {
        fprintf(stderr, "path too long\n");
        return 1;
    }

    int log_fd = open(log_path, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (log_fd < 0) {
        fprintf(stderr, "open(%s) failed: %s\n", log_path, strerror(errno));
        return 1;
    }

    char *child_argv[] = {"/bin/bash", script_path, NULL};
    int rc = spawn_and_wait("/bin/bash", child_argv, log_fd);
    close(log_fd);
    return rc;
}
