/* From a write to one `alien serve` to the answer of another's recv, by a
 * compiled client. argv: alien [block|spin] [--spin for the serves] */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#define N 300
typedef struct { int in, out; char buf[8192]; int len; } Server;
static int busy;
static uint64_t now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1000000000ull + t.tv_nsec; }
static Server serve(const char *alien, const char *name, int spin) {
    int a[2], b[2]; if (pipe(a) || pipe(b)) exit(1);
    if (!fork()) {
        dup2(a[0], 0); dup2(b[1], 1); close(a[1]); close(b[0]);
        if (spin) execl(alien, alien, "serve", "--as", name, "--spin", (char *)0);
        else execl(alien, alien, "serve", "--as", name, (char *)0);
        _exit(127);
    }
    close(a[0]); close(b[1]);
    if (busy) fcntl(b[0], F_SETFL, O_NONBLOCK);
    Server s = { a[1], b[0], {0}, 0 }; return s;
}
static void say(Server *s, const char *text) { if (write(s->in, text, strlen(text)) < 0) exit(1); }
static void answer(Server *s, char *line) {
    for (;;) {
        char *end = memchr(s->buf, '\n', s->len);
        if (end) {
            int n = end - s->buf + 1; memcpy(line, s->buf, n); line[n] = 0;
            memmove(s->buf, end + 1, s->len - n); s->len -= n; return;
        }
        int got = read(s->out, s->buf + s->len, sizeof s->buf - s->len);
        if (got > 0) s->len += got; else if (got == 0) exit(2);
    }
}
static int cmp(const void *x, const void *y) { return *(const uint64_t *)x > *(const uint64_t *)y ? 1 : -1; }
int main(int argc, char **argv) {
    busy = !strcmp(argv[2], "spin"); int spin = argc > 3;
    Server hub = serve(argv[1], "hub", spin), bob = serve(argv[1], "bob", spin);
    static uint64_t t[N]; char line[9000], text[512];
    for (int i = 0; i < N; i++) {
        snprintf(text, sizeof text, "{\"jsonrpc\":\"2.0\",\"id\":%d,\"method\":\"tools/call\",\"params\":{\"name\":\"recv\",\"arguments\":{\"timeout\":10}}}\n", i);
        say(&bob, text); usleep(30000);
        snprintf(text, sizeof text, "{\"jsonrpc\":\"2.0\",\"id\":%d,\"method\":\"tools/call\",\"params\":{\"name\":\"send\",\"arguments\":{\"line\":\"bob ?x%d well\"}}}\n", i, i % 50);
        uint64_t a = now(); say(&hub, text); answer(&bob, line); t[i] = now() - a;
        if (!strstr(line, "well")) { fprintf(stderr, "odd: %s", line); return 1; }
        answer(&hub, line);
    }
    qsort(t, N, 8, cmp);
    printf("median %4.0f us  99th %5.0f us\n", t[N / 2] / 1e3, t[N * 99 / 100] / 1e3);
    return 0;
}
