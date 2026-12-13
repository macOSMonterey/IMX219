#define _GNU_SOURCE

#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char executable_path[PATH_MAX];
    ssize_t path_length =
        readlink("/proc/self/exe", executable_path, sizeof(executable_path) - 1);
    if (path_length < 0) {
        perror("readlink");
        return 127;
    }
    executable_path[path_length] = '\0';

    char **python_argv = calloc((size_t)argc + 2, sizeof(char *));
    if (python_argv == NULL) {
        perror("calloc");
        return 127;
    }

    python_argv[0] = "/usr/bin/python3";
    python_argv[1] = executable_path;
    for (int index = 1; index < argc; ++index) {
        python_argv[index + 1] = argv[index];
    }
    python_argv[argc + 1] = NULL;

    execv(python_argv[0], python_argv);
    fprintf(stderr, "无法启动 /usr/bin/python3：%s\n", strerror(errno));
    free(python_argv);
    return 127;
}
