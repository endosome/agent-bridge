/* One sleeping wake-up: a thread writes an eventfd that another waits on in epoll. */
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <time.h>
#include <unistd.h>
#define N 2000
static int bell, done;
static volatile uint64_t sent;
static uint64_t got[N];
static uint64_t now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1000000000ull + t.tv_nsec; }
static void pin(int core) { if (core < 0) return; cpu_set_t s; CPU_ZERO(&s); CPU_SET(core, &s); pthread_setaffinity_np(pthread_self(), sizeof s, &s); }
static int a_core = -1, b_core = -1;
static void *reader(void *x) {
    pin(b_core);
    int poll = epoll_create1(0); struct epoll_event e = { .events = EPOLLIN }, got_e;
    epoll_ctl(poll, EPOLL_CTL_ADD, bell, &e);
    for (int i = 0; i < N; i++) {
        uint64_t v; epoll_wait(poll, &got_e, 1, -1); got[i] = now() - sent;
        if (read(bell, &v, 8) != 8 || write(done, &v, 8) != 8) exit(1);
    }
    return x;
}
static int cmp(const void *a, const void *b) { return *(const uint64_t *)a > *(const uint64_t *)b ? 1 : -1; }
int main(int argc, char **argv) {
    if (argc > 2) { a_core = atoi(argv[1]); b_core = atoi(argv[2]); }
    bell = eventfd(0, 0); done = eventfd(0, 0);
    pthread_t t; pthread_create(&t, 0, reader, 0); pin(a_core);
    for (int i = 0; i < N; i++) {
        usleep(1000); uint64_t one = 1, v; sent = now();
        if (write(bell, &one, 8) != 8 || read(done, &v, 8) != 8) return 1;
    }
    pthread_join(t, 0); qsort(got, N, 8, cmp);
    printf("one wake-up: median %.1f us, 99th %.1f us\n", got[N / 2] / 1e3, got[N * 99 / 100] / 1e3);
    return 0;
}
