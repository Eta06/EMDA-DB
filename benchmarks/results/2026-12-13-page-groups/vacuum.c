// Link against the benchmark's own bundled SQLite archive.
#include <stdio.h>
#include <string.h>
typedef struct sqlite3 sqlite3;
extern const char *sqlite3_libversion(void);
extern int sqlite3_open_v2(const char *, sqlite3 **, int, const char *);
extern int sqlite3_exec(sqlite3 *, const char *, int (*)(void *, int, char **, char **), void *, char **);
extern const char *sqlite3_errmsg(sqlite3 *);
extern int sqlite3_close(sqlite3 *);
static int check(void *ctx, int n, char **values, char **names) {
    if (n != 1 || !values[0] || strcmp(values[0], "ok")) return 1;
    *(int *)ctx = 1;
    return 0;
}
int main(void) {
    sqlite3 *db = NULL;
    int valid = 0;
    puts(sqlite3_libversion());
    if (sqlite3_open_v2("data/sqlite/kv.sqlite", &db, 2, NULL)) return 1;
    if (sqlite3_exec(db, "PRAGMA synchronous=FULL; VACUUM INTO 'data/compact/kv.sqlite';",
                     NULL, NULL, NULL)) {
        puts(sqlite3_errmsg(db));
        return 2;
    }
    if (sqlite3_close(db)) return 3;
    if (sqlite3_open_v2("data/compact/kv.sqlite", &db, 2, NULL)) return 4;
    if (sqlite3_exec(db, "PRAGMA integrity_check", check, &valid, NULL) || !valid) return 5;
    puts("integrity_check ok");
    return sqlite3_close(db);
}
