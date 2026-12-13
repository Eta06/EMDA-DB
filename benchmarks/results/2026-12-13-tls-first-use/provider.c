// Standalone Linux timing probe for the exact static library built by Cargo.
// The two timers forward all arguments and results. No random bytes are recorded.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/types.h>
#include <time.h>

struct rand_data;
extern int aws_lc_0_47_0_RAND_bytes(uint8_t *, size_t);
extern struct rand_data *__real_aws_lc_0_47_0_jent_entropy_collector_alloc(unsigned, unsigned);
extern ssize_t __real_aws_lc_0_47_0_jent_read_entropy(struct rand_data *, char *, size_t);

static uint64_t init_ns, read_ns;
static unsigned allocs, reads;

static uint64_t now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) abort();
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

struct rand_data *__wrap_aws_lc_0_47_0_jent_entropy_collector_alloc(unsigned osr, unsigned flags) {
    uint64_t start = now();
    struct rand_data *r = __real_aws_lc_0_47_0_jent_entropy_collector_alloc(osr, flags);
    init_ns += now() - start;
    allocs++;
    return r;
}

ssize_t __wrap_aws_lc_0_47_0_jent_read_entropy(struct rand_data *ec, char *out, size_t size) {
    uint64_t start = now();
    ssize_t n = __real_aws_lc_0_47_0_jent_read_entropy(ec, out, size);
    read_ns += now() - start;
    reads++;
    return n;
}

int main(void) {
    uint8_t data[32];
    uint64_t start = now();
    if (aws_lc_0_47_0_RAND_bytes(data, sizeof data) != 1) return 1;
    uint64_t first = now() - start;
    if (!allocs || !reads || !init_ns || !read_ns || init_ns + read_ns > first) return 2;
    printf("%lu,%lu,%lu,%u,%u\n", first, init_ns, read_ns, allocs, reads);
    return 0;
}
