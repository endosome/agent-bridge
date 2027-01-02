//! Gear 3: the same datagrams past the kernel's network stack, over `AF_XDP`.
//! Frames go between the network card's driver and memory of ours.
//!
//! The ordinary socket stays open beside this. A program in the kernel takes
//! only IPv4 UDP datagrams to our own address and port; everything else, ARP
//! and the rest of the machine's traffic included, passes on as before. So no
//! ARP and no routing is needed here: where the next hop is, is learned from the
//! frames that arrive, and the first packets go through the ordinary socket.
//!
//! The program hangs on a link that the kernel removes when this process ends,
//! however it ends.

use crate::sys::check;
use std::io;
use std::mem::{size_of, size_of_val, zeroed};
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::sync::atomic::{AtomicU32, Ordering};

const CHUNK: usize = 2048;
const INCOMING: u32 = 512; // frames for the card to fill, for each queue
const OUTGOING: u32 = 512;
const ENTRIES: u32 = 512;
const AREA: usize = (INCOMING + OUTGOING) as usize * CHUNK;
const MAX_QUEUES: usize = 64;

const ETHERNET: usize = 14;
const IP: usize = 20;
const UDP: usize = 8;
pub const HEADERS: usize = ETHERNET + IP + UDP;

/// The far end of a path as frames see it, learned from one that arrived.
#[derive(Clone, Copy, PartialEq)]
pub struct Hop {
    ours: [u8; 6],
    theirs: [u8; 6],
    ip: Ipv4Addr, // ours
}

// ---- memory and rings ------------------------------------------------------

struct Map {
    address: *mut u8,
    length: usize,
}

// SAFETY: plain memory that one thread at a time uses; the kernel's side of it is
// ordered by the ring counters.
unsafe impl Send for Map {}

impl Map {
    fn new(length: usize, fd: RawFd, offset: i64) -> io::Result<Map> {
        let flags = if fd < 0 { libc::MAP_PRIVATE | libc::MAP_ANONYMOUS } else { libc::MAP_SHARED | libc::MAP_POPULATE };
        // SAFETY: a new mapping at an address the kernel picks.
        let address = unsafe {
            libc::mmap(std::ptr::null_mut(), length, libc::PROT_READ | libc::PROT_WRITE, flags, fd, offset as libc::off_t)
        };
        if address == libc::MAP_FAILED {
            return Err(io::Error::last_os_error());
        }
        Ok(Map { address: address.cast(), length })
    }
}

impl Drop for Map {
    fn drop(&mut self) {
        // SAFETY: mapped by `new` with this length.
        unsafe { libc::munmap(self.address.cast(), self.length) };
    }
}

/// One of the four rings shared with the kernel. An entry is a frame's address
/// (fill, completion) or a descriptor (receive, transmit).
struct Ring {
    map: Map,
    offsets: libc::xdp_ring_offset,
}

impl Ring {
    fn new(fd: RawFd, offsets: libc::xdp_ring_offset, entry: usize, page: i64) -> io::Result<Ring> {
        let length = offsets.desc as usize + ENTRIES as usize * entry;
        Ok(Ring { map: Map::new(length, fd, page)?, offsets })
    }

    fn counter(&self, offset: u64) -> &AtomicU32 {
        // SAFETY: the kernel gave this offset of an aligned counter in the mapping.
        unsafe { &*self.map.address.add(offset as usize).cast::<AtomicU32>() }
    }

    fn producer(&self) -> &AtomicU32 {
        self.counter(self.offsets.producer)
    }

    fn consumer(&self) -> &AtomicU32 {
        self.counter(self.offsets.consumer)
    }

    fn wants_waking(&self) -> bool {
        self.counter(self.offsets.flags).load(Ordering::Relaxed) & libc::XDP_RING_NEED_WAKEUP != 0
    }

    fn slot<T>(&self, number: u32) -> *mut T {
        // SAFETY: the mask keeps the entry inside the mapping.
        unsafe { self.map.address.add(self.offsets.desc as usize).cast::<T>().add((number & (ENTRIES - 1)) as usize) }
    }

    /// The next entry from the kernel.
    fn pop<T: Copy>(&self) -> Option<T> {
        let at = self.consumer().load(Ordering::Relaxed);
        if self.producer().load(Ordering::Acquire) == at {
            return None;
        }
        // SAFETY: the producer counter says that the entry is written.
        let entry = unsafe { self.slot::<T>(at).read() };
        self.consumer().store(at.wrapping_add(1), Ordering::Release);
        Some(entry)
    }

    /// An entry for the kernel. False: the ring is full.
    fn push<T>(&self, entry: T) -> bool {
        let at = self.producer().load(Ordering::Relaxed);
        if at.wrapping_sub(self.consumer().load(Ordering::Acquire)) >= ENTRIES {
            return false;
        }
        // SAFETY: the kernel does not read the entry before the counter moves.
        unsafe { self.slot::<T>(at).write(entry) };
        self.producer().store(at.wrapping_add(1), Ordering::Release);
        true
    }
}

/// One `AF_XDP` socket, on one receive queue of the interface.
struct Queue {
    fd: OwnedFd,
    area: Map,
    fill: Ring,
    completion: Ring,
    receive: Ring,
    transmit: Ring,
    free: Vec<u64>,
}

fn option<T>(fd: &OwnedFd, name: libc::c_int, value: &T) -> io::Result<()> {
    // SAFETY: a pointer to a value and its size.
    check(unsafe {
        libc::setsockopt(
            fd.as_raw_fd(),
            libc::SOL_XDP,
            name,
            (value as *const T).cast(),
            size_of::<T>() as libc::socklen_t,
        )
    })?;
    Ok(())
}

fn ask<T>(fd: &OwnedFd, name: libc::c_int) -> io::Result<T> {
    // SAFETY: a zeroed plain structure of the stated size, which the kernel fills.
    unsafe {
        let mut value: T = zeroed();
        let mut length = size_of::<T>() as libc::socklen_t;
        check(libc::getsockopt(fd.as_raw_fd(), libc::SOL_XDP, name, (&mut value as *mut T).cast(), &mut length))?;
        if length as usize != size_of::<T>() {
            return Err(io::Error::other("this kernel's AF_XDP is too old"));
        }
        Ok(value)
    }
}

impl Queue {
    fn new(interface: u32, queue: u32) -> io::Result<Queue> {
        // SAFETY: the descriptor is owned right after the check.
        let fd = unsafe {
            OwnedFd::from_raw_fd(check(libc::socket(libc::AF_XDP, libc::SOCK_RAW | libc::SOCK_CLOEXEC, 0))?)
        };
        let area = Map::new(AREA, -1, 0)?;
        let memory =
            libc::xdp_umem_reg_v1 { addr: area.address as u64, len: AREA as u64, chunk_size: CHUNK as u32, headroom: 0 };
        option(&fd, libc::XDP_UMEM_REG, &memory)?;
        for ring in [libc::XDP_UMEM_FILL_RING, libc::XDP_UMEM_COMPLETION_RING, libc::XDP_RX_RING, libc::XDP_TX_RING] {
            option(&fd, ring, &ENTRIES)?;
        }
        let at: libc::xdp_mmap_offsets = ask(&fd, libc::XDP_MMAP_OFFSETS)?;
        let (raw, address, descriptor) = (fd.as_raw_fd(), size_of::<u64>(), size_of::<libc::xdp_desc>());
        let made = Queue {
            fill: Ring::new(raw, at.fr, address, libc::XDP_UMEM_PGOFF_FILL_RING as i64)?,
            completion: Ring::new(raw, at.cr, address, libc::XDP_UMEM_PGOFF_COMPLETION_RING as i64)?,
            receive: Ring::new(raw, at.rx, descriptor, libc::XDP_PGOFF_RX_RING as i64)?,
            transmit: Ring::new(raw, at.tx, descriptor, libc::XDP_PGOFF_TX_RING as i64)?,
            area,
            fd,
            free: (INCOMING..INCOMING + OUTGOING).map(|n| u64::from(n) * CHUNK as u64).collect(),
        };
        for frame in 0..INCOMING {
            made.fill.push(u64::from(frame) * CHUNK as u64);
        }
        // Always a copy. Without one, every packet that the card's queue receives would
        // land in our frames, and a side that is stopped would stop the whole queue.
        let to = libc::sockaddr_xdp {
            sxdp_family: libc::AF_XDP as u16,
            sxdp_flags: libc::XDP_USE_NEED_WAKEUP | libc::XDP_COPY,
            sxdp_ifindex: interface,
            sxdp_queue_id: queue,
            sxdp_shared_umem_fd: 0,
        };
        // SAFETY: a valid address structure and its size.
        check(unsafe { libc::bind(made.fd.as_raw_fd(), (&to as *const libc::sockaddr_xdp).cast(), size_of_val(&to) as u32) })?;
        Ok(made)
    }

    /// The bytes of a frame, if the kernel's numbers lie inside the area.
    fn frame(&mut self, address: u64, length: usize) -> Option<&mut [u8]> {
        let start = usize::try_from(address).ok()?;
        if start.checked_add(length)? > AREA {
            return None;
        }
        // SAFETY: inside the area, and the frame is ours until it goes back to a ring.
        Some(unsafe { std::slice::from_raw_parts_mut(self.area.address.add(start), length) })
    }

    fn take(&mut self, buffer: &mut [u8]) -> Option<(usize, SocketAddrV4, Hop)> {
        while let Some(entry) = self.receive.pop::<libc::xdp_desc>() {
            let got = self.frame(entry.addr, entry.len as usize).and_then(|frame| {
                let (data, from, hop) = open(frame)?;
                buffer.get_mut(..data.len())?.copy_from_slice(data);
                Some((data.len(), from, hop))
            });
            self.fill.push(entry.addr / CHUNK as u64 * CHUNK as u64);
            if got.is_some() {
                return got;
            }
        }
        if self.fill.wants_waking() {
            // SAFETY: no buffer: this only tells the driver that frames are free.
            unsafe {
                libc::recvfrom(
                    self.fd.as_raw_fd(),
                    std::ptr::null_mut(),
                    0,
                    libc::MSG_DONTWAIT,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                )
            };
        }
        None
    }

    fn put(&mut self, data: &[u8], from: SocketAddrV4, to: SocketAddrV4, hop: &Hop) -> bool {
        while let Some(address) = self.completion.pop::<u64>() {
            self.free.push(address);
        }
        let length = HEADERS + data.len();
        if length > CHUNK {
            return false;
        }
        let Some(address) = self.free.pop() else { return false };
        let Some(frame) = self.frame(address, length) else { return false };
        write(frame, data, from, to, hop);
        if !self.transmit.push(libc::xdp_desc { addr: address, len: length as u32, options: 0 }) {
            self.free.push(address);
            return false;
        }
        if self.transmit.wants_waking() {
            // SAFETY: no data: this only asks the driver to send what is in the ring.
            unsafe { libc::sendto(self.fd.as_raw_fd(), std::ptr::null(), 0, libc::MSG_DONTWAIT, std::ptr::null(), 0) };
        }
        true
    }
}

// ---- frames ----------------------------------------------------------------

fn sum(bytes: &[u8], start: u32) -> u32 {
    bytes.chunks(2).fold(start, |sum, pair| sum + u32::from(u16::from_be_bytes([pair[0], *pair.get(1).unwrap_or(&0)])))
}

fn fold(mut sum: u32) -> u16 {
    while sum > 0xffff {
        sum = (sum & 0xffff) + (sum >> 16);
    }
    !(sum as u16)
}

/// The datagram in a frame, who sent it, and the way back. The kernel's program
/// has looked at the same fields; this trusts none of them. No checksum is
/// checked: the datagram is authenticated as a whole.
fn open(frame: &[u8]) -> Option<(&[u8], SocketAddrV4, Hop)> {
    let (head, rest) = frame.split_at_checked(HEADERS)?;
    if head[12..15] != [8, 0, 0x45] || head[23] != libc::IPPROTO_UDP as u8 {
        return None;
    }
    let length = usize::from(u16::from_be_bytes([head[38], head[39]])).checked_sub(UDP)?;
    let address = |at: usize| Ipv4Addr::new(head[at], head[at + 1], head[at + 2], head[at + 3]);
    let hop = Hop { ours: head[..6].try_into().ok()?, theirs: head[6..12].try_into().ok()?, ip: address(30) };
    if hop.ours[0] & 1 != 0 || hop.theirs[0] & 1 != 0 {
        return None; // a group address is nobody's way back
    }
    let from = SocketAddrV4::new(address(26), u16::from_be_bytes([head[34], head[35]]));
    Some((rest.get(..length)?, from, hop))
}

fn write(frame: &mut [u8], data: &[u8], from: SocketAddrV4, to: SocketAddrV4, hop: &Hop) {
    let length = (UDP + data.len()) as u16;
    frame[..6].copy_from_slice(&hop.theirs);
    frame[6..12].copy_from_slice(&hop.ours);
    frame[12..14].copy_from_slice(&[8, 0]);
    let ip = &mut frame[ETHERNET..ETHERNET + IP];
    ip.copy_from_slice(&[0x45, 0, 0, 0, 0, 0, 0x40, 0, 64, 17, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
    ip[2..4].copy_from_slice(&(IP as u16 + length).to_be_bytes());
    ip[12..16].copy_from_slice(&from.ip().octets());
    ip[16..20].copy_from_slice(&to.ip().octets());
    let check = fold(sum(ip, 0));
    ip[10..12].copy_from_slice(&check.to_be_bytes());
    let addresses = sum(&ip[12..20], 17 + u32::from(length));
    let udp = &mut frame[ETHERNET + IP..];
    udp[..2].copy_from_slice(&from.port().to_be_bytes());
    udp[2..4].copy_from_slice(&to.port().to_be_bytes());
    udp[4..6].copy_from_slice(&length.to_be_bytes());
    udp[6..8].copy_from_slice(&[0, 0]);
    udp[UDP..].copy_from_slice(data);
    let check = match fold(sum(udp, addresses)) {
        0 => 0xffff, // zero would say that there is no checksum
        check => check,
    };
    udp[6..8].copy_from_slice(&check.to_be_bytes());
}

// ---- the program in the kernel ---------------------------------------------

#[repr(C)]
struct Instruction {
    code: u8,
    registers: u8, // source << 4 | destination
    offset: i16,
    value: i32,
}

fn instruction(code: u8, destination: u8, source: u8, offset: i16, value: i32) -> Instruction {
    Instruction { code, registers: source << 4 | destination, offset, value }
}

const PASS: i32 = 2;

/// Hands IPv4 UDP datagrams to `to` over to the socket of their queue. All else,
/// and all of a queue without a socket, goes on into the kernel.
fn program(map: RawFd, to: SocketAddrV4) -> Vec<Instruction> {
    const LOAD32: u8 = 0x61;
    const LOAD16: u8 = 0x69;
    const LOAD8: u8 = 0x71;
    const COPY: u8 = 0xbf;
    const SET: u8 = 0xb7;
    const ADD: u8 = 0x07;
    const AND: u8 = 0x57;
    const GREATER: u8 = 0x2d;
    const DIFFERENT: u8 = 0x56; // compares 32 bits
    const CALL: u8 = 0x85;
    const EXIT: u8 = 0x95;
    const REDIRECT_MAP: i32 = 51;
    // As the processor reads two or four bytes that are in network order.
    let two = |value: u16| i32::from(u16::from_ne_bytes(value.to_be_bytes()));
    let ip = i32::from_ne_bytes(to.ip().octets());
    let mut code = vec![
        instruction(LOAD32, 6, 1, 0, 0), // r6: first byte of the frame
        instruction(LOAD32, 7, 1, 4, 0), // r7: behind its last
        instruction(COPY, 2, 6, 0, 0),
        instruction(ADD, 2, 0, 0, HEADERS as i32),
        instruction(GREATER, 2, 7, 0, 0),
        instruction(LOAD16, 3, 6, 12, 0),
        instruction(DIFFERENT, 3, 0, 0, two(0x0800)), // IPv4
        instruction(LOAD8, 3, 6, 14, 0),
        instruction(DIFFERENT, 3, 0, 0, 0x45), // without options
        instruction(LOAD8, 3, 6, 23, 0),
        instruction(DIFFERENT, 3, 0, 0, 17), // UDP
        instruction(LOAD16, 3, 6, 20, 0),
        instruction(AND, 3, 0, 0, two(0x3fff)),
        instruction(DIFFERENT, 3, 0, 0, 0), // not a fragment
        instruction(LOAD32, 3, 6, 30, 0),
        instruction(DIFFERENT, 3, 0, 0, ip),
        instruction(LOAD16, 3, 6, 36, 0),
        instruction(DIFFERENT, 3, 0, 0, two(to.port())),
        instruction(LOAD32, 2, 1, 16, 0), // the receive queue
        instruction(0x18, 1, 1, 0, map),  // the map, in two instructions
        instruction(0, 0, 0, 0, 0),
        instruction(SET, 3, 0, 0, PASS), // for a queue without a socket
        instruction(CALL, 0, 0, 0, REDIRECT_MAP),
        instruction(EXIT, 0, 0, 0, 0),
        instruction(SET, 0, 0, 0, PASS),
        instruction(EXIT, 0, 0, 0, 0),
    ];
    let pass = code.len() - 2;
    for (at, one) in code.iter_mut().enumerate() {
        if one.code == GREATER || one.code == DIFFERENT {
            one.offset = (pass - at - 1) as i16;
        }
    }
    code
}

const MAP_CREATE: i32 = 0;
const MAP_UPDATE: i32 = 2;
const PROGRAM_LOAD: i32 = 5;
const LINK_CREATE: i32 = 28;

/// One call of bpf(2). `attributes` is the front of the kernel's union, as words.
fn bpf<const N: usize>(command: i32, attributes: [u32; N]) -> io::Result<i32> {
    // SAFETY: the kernel reads N words, and what the addresses in them point to
    // lives in the caller.
    check(unsafe { libc::syscall(libc::SYS_bpf, command, attributes.as_ptr(), size_of_val(&attributes)) } as i32)
}

fn owned(fd: i32) -> OwnedFd {
    // SAFETY: bpf(2) just made this descriptor for us.
    unsafe { OwnedFd::from_raw_fd(fd) }
}

fn halves<T>(pointer: *const T) -> [u32; 2] {
    let value = (pointer as u64).to_ne_bytes();
    [u32::from_ne_bytes(value[..4].try_into().unwrap()), u32::from_ne_bytes(value[4..].try_into().unwrap())]
}

fn socket_map(queues: u32) -> io::Result<OwnedFd> {
    const XSKMAP: u32 = 17;
    bpf(MAP_CREATE, [XSKMAP, 4, 4, queues]).map(owned)
}

fn load(code: &[Instruction]) -> io::Result<OwnedFd> {
    const XDP: u32 = 6;
    let [at, above] = halves(code.as_ptr());
    let license = c"GPL";
    let [l, icense] = halves(license.as_ptr());
    bpf(PROGRAM_LOAD, [XDP, code.len() as u32, at, above, l, icense]).map(owned)
}

fn attach(program: &OwnedFd, interface: u32) -> io::Result<OwnedFd> {
    const TYPE: u32 = 37; // BPF_XDP
    const ANY: u32 = 0;
    const GENERIC: u32 = 2;
    // In the driver where it can, else in the kernel's generic place.
    let link = |flags| bpf(LINK_CREATE, [program.as_raw_fd() as u32, interface, TYPE, flags]);
    link(ANY)
        .or_else(|error| if error.raw_os_error() == Some(libc::EBUSY) { Err(error) } else { link(GENERIC) })
        .map(owned)
}

// ---- an interface ----------------------------------------------------------

pub struct Xdp {
    queues: Vec<Queue>,
    ours: SocketAddrV4,
    turn: usize,
    _link: OwnedFd,
    _program: OwnedFd,
    _map: OwnedFd,
}

/// Does the interface have this address, as its first or as another one?
pub fn holds(name: &str, address: Ipv4Addr) -> bool {
    let mut found = false;
    // SAFETY: the list and its strings live until freeifaddrs, and an address of the
    // family AF_INET is a sockaddr_in.
    unsafe {
        let mut list: *mut libc::ifaddrs = std::ptr::null_mut();
        if libc::getifaddrs(&mut list) != 0 {
            return false;
        }
        let mut next = list;
        while let Some(one) = next.as_ref() {
            if !one.ifa_addr.is_null() && i32::from((*one.ifa_addr).sa_family) == libc::AF_INET {
                let its = std::ptr::read_unaligned(one.ifa_addr.cast::<libc::sockaddr_in>()).sin_addr.s_addr;
                let label = std::ffi::CStr::from_ptr(one.ifa_name).to_bytes();
                // A second address may be labelled eth0:1.
                let label = label.split(|&byte| byte == b':').next();
                found |= label == Some(name.as_bytes()) && Ipv4Addr::from(u32::from_be(its)) == address;
            }
            next = one.ifa_next;
        }
        libc::freeifaddrs(list);
    }
    found
}

/// The interface's own IPv4 address.
pub fn address_of(name: &str) -> Result<Ipv4Addr, String> {
    let wrong = || format!("No interface {name} with an IPv4 address.");
    if name.is_empty() || name.len() >= libc::IFNAMSIZ || name.contains('/') || name.contains('\0') {
        return Err(wrong());
    }
    // SAFETY: a zeroed request that holds the name and its final zero byte, which
    // the kernel fills with an address.
    unsafe {
        let mut request: libc::ifreq = zeroed();
        for (to, from) in request.ifr_name.iter_mut().zip(name.bytes()) {
            *to = from as libc::c_char;
        }
        let socket = check(libc::socket(libc::AF_INET, libc::SOCK_DGRAM | libc::SOCK_CLOEXEC, 0)).map_err(|e| e.to_string())?;
        let socket = OwnedFd::from_raw_fd(socket);
        check(libc::ioctl(socket.as_raw_fd(), libc::SIOCGIFADDR as _, &mut request)).map_err(|_| wrong())?;
        let address = (&request.ifr_ifru.ifru_addr as *const libc::sockaddr).cast::<libc::sockaddr_in>().read_unaligned();
        Ok(Ipv4Addr::from(address.sin_addr.s_addr.to_ne_bytes()))
    }
}

impl Xdp {
    /// Takes the datagrams to `ours` off the interface `name`.
    pub fn open(name: &str, ours: SocketAddrV4) -> Result<Xdp, String> {
        let refused = |what: &str, error: io::Error| {
            let hint = match error.raw_os_error() {
                Some(libc::EPERM | libc::EACCES) => {
                    let program = std::env::current_exe().map(|path| path.display().to_string());
                    format!(
                        " It needs root, or a program with these rights: sudo setcap cap_net_admin,cap_net_raw,cap_bpf+ep '{}'",
                        program.unwrap_or_else(|_| "alien".into())
                    )
                }
                Some(libc::ENOBUFS) => " Raise the limit on locked memory (ulimit -l).".into(),
                Some(libc::EBUSY) => " Another program already uses XDP on this interface.".into(),
                Some(libc::EAFNOSUPPORT) => " This kernel has no AF_XDP.".into(),
                _ => String::new(),
            };
            format!("--xdp {name}: {what}: {error}.{hint}")
        };
        let directory = format!("/sys/class/net/{name}/queues");
        let count = std::fs::read_dir(&directory)
            .map_err(|e| refused("no such interface", e))?
            .flatten()
            .filter(|entry| entry.file_name().to_string_lossy().starts_with("rx-"))
            .count()
            .clamp(1, MAX_QUEUES);
        let index = std::fs::read_to_string(format!("/sys/class/net/{name}/ifindex"))
            .ok()
            .and_then(|text| text.trim().parse::<u32>().ok())
            .ok_or_else(|| format!("--xdp {name}: no such interface."))?;
        let mut queues = Vec::new();
        for queue in 0..count as u32 {
            queues.push(Queue::new(index, queue).map_err(|e| refused("cannot open a socket on it", e))?);
        }
        let map = socket_map(count as u32).map_err(|e| refused("bpf", e))?;
        for (number, queue) in queues.iter().enumerate() {
            let (key, value) = (number as u32, queue.fd.as_raw_fd());
            let ([k, ey], [v, alue]) = (halves(&key), halves(&value));
            bpf(MAP_UPDATE, [map.as_raw_fd() as u32, 0, k, ey, v, alue, 0, 0]).map_err(|e| refused("bpf", e))?;
        }
        let program = load(&program(map.as_raw_fd(), ours)).map_err(|e| refused("loading the filter", e))?;
        let link = attach(&program, index).map_err(|e| refused("attaching the filter", e))?;
        eprintln!("Datagrams to {ours} on {name} go past the kernel. Everything else is untouched.");
        Ok(Xdp { queues, ours, turn: 0, _link: link, _program: program, _map: map })
    }

    pub fn descriptors(&self) -> impl Iterator<Item = RawFd> + '_ {
        self.queues.iter().map(|queue| queue.fd.as_raw_fd())
    }

    pub fn take(&mut self, buffer: &mut [u8]) -> Option<(usize, SocketAddr, Hop)> {
        for _ in 0..self.queues.len() {
            self.turn = (self.turn + 1) % self.queues.len();
            if let Some((length, from, hop)) = self.queues[self.turn].take(buffer) {
                return Some((length, SocketAddr::V4(from), hop));
            }
        }
        None
    }

    /// False: not sent, and the ordinary socket should.
    pub fn put(&mut self, data: &[u8], to: SocketAddr, hop: &Hop) -> bool {
        let SocketAddr::V4(to) = to else { return false };
        hop.ip == *self.ours.ip() && self.queues[0].put(data, self.ours, to, hop)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fuzz::Chance;

    fn frame(data: &[u8]) -> Vec<u8> {
        let hop = Hop { ours: [2, 0, 0, 0, 0, 1], theirs: [2, 0, 0, 0, 0, 2], ip: Ipv4Addr::new(10, 0, 0, 1) };
        let mut frame = vec![0xaa; HEADERS + data.len()];
        write(&mut frame, data, "10.0.0.1:7700".parse().unwrap(), "10.0.0.2:40000".parse().unwrap(), &hop);
        frame
    }

    #[test]
    fn a_written_frame_reads_back_as_the_other_end_sees_it() {
        for data in [&b""[..], b"x", b"even", &[7; 1232]] {
            let frame = frame(data);
            let (got, from, hop) = open(&frame).unwrap();
            assert_eq!((got, from), (data, "10.0.0.1:7700".parse().unwrap()));
            assert_eq!((hop.ours, hop.theirs), ([2, 0, 0, 0, 0, 2], [2, 0, 0, 0, 0, 1]));
            assert_eq!(hop.ip, Ipv4Addr::new(10, 0, 0, 2));
            // Checksums add up to all ones, with the addresses for UDP.
            assert_eq!(fold(sum(&frame[14..34], 0)), 0);
            let length = (UDP + data.len()) as u32;
            assert_eq!(fold(sum(&frame[34..], sum(&frame[26..34], 17 + length))), 0);
        }
    }

    #[test]
    fn a_short_frame_padded_by_the_card_keeps_its_length() {
        let mut padded = frame(b"abc");
        padded.resize(60, 0);
        assert_eq!(open(&padded).unwrap().0, b"abc");
    }

    #[test]
    fn no_damaged_frame_is_read_past_its_end() {
        let templates = vec![frame(b"some data"), frame(b"")];
        let mut chance = Chance(0x1999);
        for _ in 0..200_000 {
            let data = chance.damaged(&templates);
            if let Some((got, ..)) = open(&data) {
                assert!(HEADERS + got.len() <= data.len());
            }
        }
    }
}
