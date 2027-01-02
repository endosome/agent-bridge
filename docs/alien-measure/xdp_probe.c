/* Does this kernel let a container open AF_XDP on its veth, in copy mode? */
#include <errno.h>
#include <linux/bpf.h>
#include <linux/if_link.h>
#include <linux/if_xdp.h>
#include <stdint.h>
#include <sys/syscall.h>
#include <net/if.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>
#ifndef AF_XDP
#define AF_XDP 44
#define SOL_XDP 283
#endif
#define STEP(what, call) do { if ((call) < 0) { printf("%s: failed: %s\n", what, strerror(errno)); return 1; } printf("%s: ok\n", what); } while (0)
int main(void) {
    int fd; STEP("socket(AF_XDP)", fd = socket(AF_XDP, SOCK_RAW, 0));
    size_t size = 2048 * 2048;
    void *area = mmap(0, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    struct xdp_umem_reg reg = { .addr = (unsigned long)area, .len = size, .chunk_size = 2048 };
    STEP("register the packet memory", setsockopt(fd, SOL_XDP, XDP_UMEM_REG, &reg, sizeof reg));
    int entries = 1024;
    STEP("fill ring", setsockopt(fd, SOL_XDP, XDP_UMEM_FILL_RING, &entries, sizeof entries));
    STEP("completion ring", setsockopt(fd, SOL_XDP, XDP_UMEM_COMPLETION_RING, &entries, sizeof entries));
    STEP("receive ring", setsockopt(fd, SOL_XDP, XDP_RX_RING, &entries, sizeof entries));
    STEP("transmit ring", setsockopt(fd, SOL_XDP, XDP_TX_RING, &entries, sizeof entries));
    struct sockaddr_xdp to = { .sxdp_family = AF_XDP, .sxdp_ifindex = if_nametoindex("eth0"), .sxdp_queue_id = 0, .sxdp_flags = XDP_COPY };
    STEP("bind to eth0 queue 0, copy mode", bind(fd, (struct sockaddr *)&to, sizeof to));
    union bpf_attr a;
    memset(&a, 0, sizeof a); a.map_type = BPF_MAP_TYPE_XSKMAP; a.key_size = 4; a.value_size = 4; a.max_entries = 4;
    int map; STEP("create the socket map (bpf)", map = syscall(__NR_bpf, BPF_MAP_CREATE, &a, sizeof a));
    uint32_t key = 0, value = fd;
    memset(&a, 0, sizeof a); a.map_fd = map; a.key = (uintptr_t)&key; a.value = (uintptr_t)&value;
    STEP("put the socket in the map", syscall(__NR_bpf, BPF_MAP_UPDATE_ELEM, &a, sizeof a));
    struct bpf_insn code[] = {
        { .code = BPF_LDX | BPF_MEM | BPF_W, .dst_reg = 2, .src_reg = 1, .off = 16 },   /* rx_queue_index */
        { .code = BPF_LD | BPF_DW | BPF_IMM, .dst_reg = 1, .src_reg = BPF_PSEUDO_MAP_FD, .imm = map }, {0},
        { .code = BPF_ALU64 | BPF_MOV | BPF_K, .dst_reg = 3, .imm = XDP_PASS },
        { .code = BPF_JMP | BPF_CALL, .imm = BPF_FUNC_redirect_map },
        { .code = BPF_JMP | BPF_EXIT },
    };
    memset(&a, 0, sizeof a); a.prog_type = BPF_PROG_TYPE_XDP; a.insns = (uintptr_t)code; a.insn_cnt = sizeof code / sizeof code[0]; a.license = (uintptr_t)"GPL";
    int program; STEP("load the redirect program", program = syscall(__NR_bpf, BPF_PROG_LOAD, &a, sizeof a));
    memset(&a, 0, sizeof a); a.link_create.prog_fd = program; a.link_create.target_ifindex = to.sxdp_ifindex; a.link_create.attach_type = BPF_XDP; a.link_create.flags = XDP_FLAGS_SKB_MODE;
    STEP("attach it to eth0", syscall(__NR_bpf, BPF_LINK_CREATE, &a, sizeof a));
    return 0;
}
