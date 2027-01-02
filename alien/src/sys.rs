//! The system calls. With `ring.rs` and `xdp.rs` the only place with `unsafe`.

use std::ffi::CString;
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::net::UnixStream;

pub fn check(result: libc::c_int) -> io::Result<libc::c_int> {
    if result < 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(result)
    }
}

/// Nanoseconds of the machine's monotonic clock: one clock for all processes here.
pub fn now_ns() -> u64 {
    let mut time = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    // SAFETY: a valid pointer to a timespec.
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut time) };
    time.tv_sec as u64 * 1_000_000_000 + time.tv_nsec as u64
}

pub fn uid() -> u32 {
    // SAFETY: cannot fail.
    unsafe { libc::getuid() }
}

pub fn random(buffer: &mut [u8]) -> io::Result<()> {
    let mut done = 0;
    while done < buffer.len() {
        // SAFETY: the pointer and length describe the rest of the buffer.
        let got = unsafe { libc::getrandom(buffer[done..].as_mut_ptr().cast(), buffer.len() - done, 0) };
        if got < 0 {
            let error = io::Error::last_os_error();
            if error.kind() != io::ErrorKind::Interrupted {
                return Err(error);
            }
        } else {
            done += got as usize;
        }
    }
    Ok(())
}

pub fn random_u64() -> u64 {
    let mut bytes = [0u8; 8];
    // Without randomness there is nothing safe to do.
    random(&mut bytes).expect("getrandom");
    u64::from_le_bytes(bytes)
}

/// An anonymous file in memory of a fixed size that nobody can change.
pub fn sealed_memory(size: usize) -> io::Result<OwnedFd> {
    let name = CString::new("alien-ring").unwrap();
    // SAFETY: a valid C string; the descriptor is owned right after the check.
    let fd = unsafe {
        let raw = check(libc::memfd_create(name.as_ptr(), libc::MFD_CLOEXEC | libc::MFD_ALLOW_SEALING))?;
        OwnedFd::from_raw_fd(raw)
    };
    // SAFETY: a descriptor we own.
    unsafe {
        check(libc::ftruncate(fd.as_raw_fd(), size as libc::off_t))?;
        let seals = libc::F_SEAL_SHRINK | libc::F_SEAL_GROW | libc::F_SEAL_SEAL;
        check(libc::fcntl(fd.as_raw_fd(), libc::F_ADD_SEALS, seals))?;
    }
    Ok(fd)
}

/// A shared mapping of a whole file.
pub struct Mapping {
    address: *mut u8,
    length: usize,
}

// SAFETY: the mapping is plain memory; `ring.rs` orders every access to it.
unsafe impl Send for Mapping {}
unsafe impl Sync for Mapping {}

impl Mapping {
    /// Maps `length` bytes, after checking that the file really holds them and
    /// cannot shrink: a later access would otherwise kill this process.
    pub fn new(fd: &OwnedFd, length: usize) -> io::Result<Mapping> {
        // SAFETY: a descriptor we own, and a valid pointer to a stat buffer.
        unsafe {
            let mut stat: libc::stat = std::mem::zeroed();
            check(libc::fstat(fd.as_raw_fd(), &mut stat))?;
            let seals = check(libc::fcntl(fd.as_raw_fd(), libc::F_GET_SEALS))?;
            if (stat.st_size as usize) < length || seals & libc::F_SEAL_SHRINK == 0 {
                return Err(io::Error::new(io::ErrorKind::InvalidData, "not a sealed ring"));
            }
            let address = libc::mmap(
                std::ptr::null_mut(),
                length,
                libc::PROT_READ | libc::PROT_WRITE,
                libc::MAP_SHARED,
                fd.as_raw_fd(),
                0,
            );
            if address == libc::MAP_FAILED {
                return Err(io::Error::last_os_error());
            }
            Ok(Mapping { address: address.cast(), length })
        }
    }

    pub fn address(&self) -> *mut u8 {
        self.address
    }

    pub fn len(&self) -> usize {
        self.length
    }

    /// Keep the first `length` bytes in memory, where the limit allows.
    pub fn lock(&self, offset: usize, length: usize) {
        if offset + length <= self.length {
            // SAFETY: inside the mapping. A refusal changes nothing.
            unsafe { libc::mlock(self.address.add(offset).cast(), length) };
        }
    }
}

impl Drop for Mapping {
    fn drop(&mut self) {
        // SAFETY: mapped by `new` with this length.
        unsafe { libc::munmap(self.address.cast(), self.length) };
    }
}

/// A doorbell: a sleeper waits for it in `epoll`, a writer rings it.
pub fn eventfd() -> io::Result<OwnedFd> {
    // SAFETY: the descriptor is owned right after the check.
    unsafe {
        let raw = check(libc::eventfd(0, libc::EFD_CLOEXEC | libc::EFD_NONBLOCK))?;
        Ok(OwnedFd::from_raw_fd(raw))
    }
}

pub fn ring_bell(fd: &OwnedFd) {
    let one: u64 = 1;
    // SAFETY: eight valid bytes. A full counter means it is ringing anyway.
    unsafe { libc::write(fd.as_raw_fd(), (&one as *const u64).cast(), 8) };
}

pub fn silence_bell(fd: &OwnedFd) {
    let mut count: u64 = 0;
    // SAFETY: eight valid bytes; the descriptor does not block.
    unsafe { libc::read(fd.as_raw_fd(), (&mut count as *mut u64).cast(), 8) };
}

/// Which descriptors to wait for; `u64` tokens come back.
pub struct Poll {
    fd: OwnedFd,
    events: Vec<libc::epoll_event>,
}

pub const READ: u32 = libc::EPOLLIN as u32;
pub const ERROR: u32 = libc::EPOLLERR as u32;

/// Takes a pending error off a socket, or `epoll` would report it for ever.
pub fn clear_error(fd: RawFd) {
    let mut error: libc::c_int = 0;
    let mut length = std::mem::size_of::<libc::c_int>() as libc::socklen_t;
    // SAFETY: an int and its size.
    unsafe {
        libc::getsockopt(fd, libc::SOL_SOCKET, libc::SO_ERROR, (&mut error as *mut libc::c_int).cast(), &mut length)
    };
}

impl Poll {
    pub fn new() -> io::Result<Poll> {
        // SAFETY: the descriptor is owned right after the check.
        let fd = unsafe { OwnedFd::from_raw_fd(check(libc::epoll_create1(libc::EPOLL_CLOEXEC))?) };
        Ok(Poll { fd, events: vec![libc::epoll_event { events: 0, u64: 0 }; 64] })
    }

    fn control(&self, op: i32, fd: RawFd, token: u64, interest: u32) -> io::Result<()> {
        let mut event = libc::epoll_event { events: interest, u64: token };
        // SAFETY: a valid event structure.
        check(unsafe { libc::epoll_ctl(self.fd.as_raw_fd(), op, fd, &mut event) })?;
        Ok(())
    }

    pub fn add(&self, fd: RawFd, token: u64) -> io::Result<()> {
        self.control(libc::EPOLL_CTL_ADD, fd, token, READ)
    }

    /// Before closing: a duplicate of the descriptor would keep it watched.
    pub fn remove(&self, fd: RawFd) {
        let _ = self.control(libc::EPOLL_CTL_DEL, fd, 0, 0);
    }

    /// Waits at most `timeout_ns`, rounded up to a microsecond, and puts the
    /// tokens that are ready into `ready`.
    pub fn wait(&mut self, timeout_ns: u64, ready: &mut Vec<(u64, u32)>) {
        ready.clear();
        // The kernel's own timespec, and the call by its number: the C library
        // of the static build has neither.
        let time: [i64; 2] = [(timeout_ns / 1_000_000_000) as i64, (timeout_ns % 1_000_000_000) as i64];
        // SAFETY: the array holds `len` events and the timespec is valid.
        let count = unsafe {
            libc::syscall(
                libc::SYS_epoll_pwait2,
                self.fd.as_raw_fd(),
                self.events.as_mut_ptr(),
                self.events.len() as libc::c_int,
                time.as_ptr(),
                std::ptr::null::<libc::sigset_t>(),
                0usize,
            )
        } as i32;
        let count = if count < 0 && io::Error::last_os_error().raw_os_error() == Some(libc::ENOSYS) {
            // SAFETY: as above. Older kernels count in milliseconds.
            unsafe {
                libc::epoll_wait(
                    self.fd.as_raw_fd(),
                    self.events.as_mut_ptr(),
                    self.events.len() as i32,
                    (timeout_ns.div_ceil(1_000_000)).min(i32::MAX as u64) as i32,
                )
            }
        } else {
            count
        };
        for event in &self.events[..count.max(0) as usize] {
            ready.push((event.u64, event.events));
        }
    }
}

/// Waits for any of these descriptors, each with what to look for, and gives back
/// what was found on each. Errors and hang-ups are always looked for.
pub fn wait_for(watched: &[(RawFd, i16)], spin: bool) -> Vec<i16> {
    let mut list: Vec<libc::pollfd> =
        watched.iter().map(|&(fd, events)| libc::pollfd { fd, events, revents: 0 }).collect();
    // SAFETY: the list holds this many records.
    while unsafe { libc::poll(list.as_mut_ptr(), list.len() as libc::nfds_t, if spin { 0 } else { -1 }) } <= 0 {
        std::hint::spin_loop();
    }
    list.iter().map(|one| one.revents).collect()
}

/// Reads what there is, without a buffer that would hide some of it from `wait_for`.
/// Zero: it has ended.
pub fn read_some(fd: RawFd, buffer: &mut [u8]) -> usize {
    loop {
        // SAFETY: the pointer and length describe the buffer.
        let got = unsafe { libc::read(fd, buffer.as_mut_ptr().cast(), buffer.len()) };
        if got >= 0 || io::Error::last_os_error().kind() != io::ErrorKind::Interrupted {
            return got.max(0) as usize;
        }
    }
}

/// The user at the other end of a Unix socket.
pub fn peer_uid(stream: &UnixStream) -> io::Result<u32> {
    let mut credentials = libc::ucred { pid: 0, uid: 0, gid: 0 };
    let mut length = std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    // SAFETY: a buffer of the stated length.
    check(unsafe {
        libc::getsockopt(
            stream.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&mut credentials as *mut libc::ucred).cast(),
            &mut length,
        )
    })?;
    Ok(credentials.uid)
}

const MAX_FDS: usize = 4;

/// One message with descriptors attached.
pub fn send_with_fds(stream: &UnixStream, data: &[u8], fds: &[RawFd]) -> io::Result<()> {
    assert!(fds.len() <= MAX_FDS && !data.is_empty());
    let mut space = [0u64; 8];
    let mut part = libc::iovec { iov_base: data.as_ptr() as *mut _, iov_len: data.len() };
    // SAFETY: the header points at `part` and `space`, which outlive the call,
    // and `space` is large and aligned enough for MAX_FDS descriptors.
    unsafe {
        let mut message: libc::msghdr = std::mem::zeroed();
        message.msg_iov = &mut part;
        message.msg_iovlen = 1;
        if !fds.is_empty() {
            let bytes = std::mem::size_of_val(fds) as u32;
            message.msg_control = space.as_mut_ptr().cast();
            message.msg_controllen = libc::CMSG_SPACE(bytes) as _;
            let header = libc::CMSG_FIRSTHDR(&message);
            (*header).cmsg_level = libc::SOL_SOCKET;
            (*header).cmsg_type = libc::SCM_RIGHTS;
            (*header).cmsg_len = libc::CMSG_LEN(bytes) as _;
            std::ptr::copy_nonoverlapping(fds.as_ptr(), libc::CMSG_DATA(header).cast(), fds.len());
        }
        let sent = libc::sendmsg(stream.as_raw_fd(), &message, libc::MSG_NOSIGNAL);
        if sent != data.len() as isize {
            return Err(io::Error::last_os_error());
        }
    }
    Ok(())
}

/// The bytes of one message and the descriptors that came with it.
pub fn receive_with_fds(stream: &UnixStream, buffer: &mut [u8]) -> io::Result<(usize, Vec<OwnedFd>)> {
    let mut space = [0u64; 8];
    let mut part = libc::iovec { iov_base: buffer.as_mut_ptr().cast(), iov_len: buffer.len() };
    let mut fds = Vec::new();
    // SAFETY: as in `send_with_fds`; every received descriptor is owned at once.
    unsafe {
        let mut message: libc::msghdr = std::mem::zeroed();
        message.msg_iov = &mut part;
        message.msg_iovlen = 1;
        message.msg_control = space.as_mut_ptr().cast();
        message.msg_controllen = std::mem::size_of_val(&space) as _;
        let got = libc::recvmsg(stream.as_raw_fd(), &mut message, libc::MSG_CMSG_CLOEXEC);
        if got < 0 {
            return Err(io::Error::last_os_error());
        }
        let mut header = libc::CMSG_FIRSTHDR(&message);
        while !header.is_null() {
            if (*header).cmsg_level == libc::SOL_SOCKET && (*header).cmsg_type == libc::SCM_RIGHTS {
                let bytes = (*header).cmsg_len as usize - libc::CMSG_LEN(0) as usize;
                let data = libc::CMSG_DATA(header).cast::<RawFd>();
                for index in 0..bytes / std::mem::size_of::<RawFd>() {
                    fds.push(OwnedFd::from_raw_fd(std::ptr::read_unaligned(data.add(index))));
                }
            }
            header = libc::CMSG_NXTHDR(&message, header);
        }
        Ok((got as usize, fds))
    }
}

/// Pin the calling thread to one core.
pub fn pin_to_core(core: usize) -> io::Result<()> {
    if core >= libc::CPU_SETSIZE as usize {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "no such core"));
    }
    // SAFETY: a zeroed set with one valid bit.
    unsafe {
        let mut set: libc::cpu_set_t = std::mem::zeroed();
        libc::CPU_SET(core, &mut set);
        check(libc::sched_setaffinity(0, std::mem::size_of_val(&set), &set))?;
    }
    Ok(())
}

/// Gives up every capability of this thread and of those it starts later; root
/// keeps its own. A program that root gave some (setcap) needs them only to open its
/// sockets. Other threads keep theirs, so each that is already running calls this too.
pub fn drop_capabilities() -> io::Result<()> {
    if uid() == 0 {
        return Ok(());
    }
    let header: [u32; 2] = [0x2008_0522, 0]; // the layout's version, this thread
    let none = [0u32; 6];
    // SAFETY: both point to memory of the layout that the version names.
    if unsafe { libc::syscall(libc::SYS_capset, header.as_ptr(), none.as_ptr()) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

static STOP: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

extern "C" fn on_signal(_: libc::c_int) {
    STOP.store(true, std::sync::atomic::Ordering::SeqCst);
}

/// SIGTERM, SIGHUP and SIGINT ask the loop to end; a broken pipe is an error.
pub fn catch_signals() {
    // SAFETY: the handler only stores to an atomic.
    unsafe {
        let mut action: libc::sigaction = std::mem::zeroed();
        action.sa_sigaction = on_signal as *const () as usize;
        for number in [libc::SIGTERM, libc::SIGHUP, libc::SIGINT] {
            libc::sigaction(number, &action, std::ptr::null_mut());
        }
        libc::signal(libc::SIGPIPE, libc::SIG_IGN);
    }
}

pub fn stop_requested() -> bool {
    STOP.load(std::sync::atomic::Ordering::SeqCst)
}

/// Opens a file in `directory` by a name without a slash, never through a link.
pub fn open_in(directory: &OwnedFd, name: &str, flags: i32) -> io::Result<OwnedFd> {
    let name = CString::new(name).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
    // SAFETY: a valid C string; the descriptor is owned right after the check.
    unsafe {
        let raw = check(libc::openat(
            directory.as_raw_fd(),
            name.as_ptr(),
            flags | libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK,
            0o600 as libc::c_uint,
        ))?;
        Ok(OwnedFd::from_raw_fd(raw))
    }
}
