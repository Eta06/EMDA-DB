#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* Inject only at the exact derived-file destination in the disposable fixture. */
int rename(const char *from, const char *to) {
    int (*real_rename)(const char *, const char *) = dlsym(RTLD_NEXT, "rename");
    if (!real_rename) {
        errno = ENOSYS;
        return -1;
    }
    const char *target = getenv("EMDA_CRASH_TARGET");
    const char *phase = getenv("EMDA_CRASH_PHASE");
    if (!target || !phase || strcmp(to, target) != 0)
        return real_rename(from, to);
    if (strcmp(phase, "before") == 0)
        raise(SIGSTOP);
    int result = real_rename(from, to);
    if (result == 0 && strcmp(phase, "after") == 0)
        raise(SIGSTOP);
    return result;
}
