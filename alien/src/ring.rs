//! A ring in shared memory with one writer and one reader.
//!
//! Records are `length u32 | bytes`, padded to 8. A length of `u32::MAX` means:
//! go on at the start. Each end keeps its own position to itself and checks the
//! other's before using it, so a hostile peer can spoil only its own ring.
//!
//! Sleeping without a lost wake-up: the reader sets `sleeping`, looks at `head`
//! once more, and only then waits for its doorbell. The writer publishes `head`
//! and then looks at `sleeping`. All four accesses are sequentially consistent.

use crate::sys::Mapping;
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering::*};
use std::sync::Arc;

const LINE: usize = 128; // two cache lines, so that a prefetch shares nothing
pub const HEADER: usize = 5 * LINE;
const WRAP: u32 = u32::MAX;

#[repr(C)]
struct Header {
    head: AtomicU64, // written by the writer
    _a: [u8; LINE - 8],
    tail: AtomicU64, // written by the reader
    _b: [u8; LINE - 8],
    sleeping: AtomicU32, // the reader: ring my bell
    _c: [u8; LINE - 4],
    closed: AtomicU32, // why the writer gave up on this ring
    _d: [u8; LINE - 4],
    beat: AtomicU64, // the writer is alive
    state: AtomicU32, // what the writer is doing
    _e: [u8; LINE - 12],
}

const _: () = assert!(std::mem::size_of::<Header>() == HEADER);

/// One end's view of the ring at `offset` of a mapping.
struct Ring {
    map: Arc<Mapping>,
    offset: usize,
    capacity: u64,
}

impl Ring {
    fn new(map: Arc<Mapping>, offset: usize, capacity: usize) -> Ring {
        assert!(capacity.is_power_of_two() && capacity >= 64);
        assert!(offset % LINE == 0 && offset + HEADER + capacity <= map.len());
        Ring { map, offset, capacity: capacity as u64 }
    }

    fn header(&self) -> &Header {
        // SAFETY: inside the mapping (checked in `new`), aligned, and every
        // field is atomic, so that the other process may change it.
        unsafe { &*self.map.address().add(self.offset).cast::<Header>() }
    }

    fn data(&self, position: u64) -> *mut u8 {
        // SAFETY: the remainder is below the capacity.
        unsafe { self.map.address().add(self.offset + HEADER + (position & (self.capacity - 1)) as usize) }
    }
}

#[derive(Debug, PartialEq)]
pub enum Fault {
    /// No room: the reader does not keep up.
    Full,
    /// The other end wrote something that cannot be.
    Broken,
}

fn record(length: usize) -> u64 {
    (4 + length as u64 + 7) & !7
}

pub struct Writer {
    ring: Ring,
    head: u64, // our own; the shared copy is only ever written
}

impl Writer {
    pub fn new(map: Arc<Mapping>, offset: usize, capacity: usize) -> Writer {
        let ring = Ring::new(map, offset, capacity);
        let head = ring.header().head.load(Relaxed) & !7;
        Writer { ring, head }
    }

    /// Would a record of `length` bytes fit now?
    pub fn room(&self, length: usize) -> Result<bool, Fault> {
        let tail = self.ring.header().tail.load(Acquire);
        let used = self.head.wrapping_sub(tail);
        if used > self.ring.capacity {
            return Err(Fault::Broken);
        }
        let size = record(length);
        let left = self.ring.capacity - (self.head & (self.ring.capacity - 1));
        let need = if size > left { left + size } else { size };
        Ok(used + need <= self.ring.capacity)
    }

    /// Publishes one record made of two parts. True if the reader's bell must ring.
    pub fn push(&mut self, first: &[u8], second: &[u8]) -> Result<bool, Fault> {
        let length = first.len() + second.len();
        if !self.room(length)? {
            return Err(Fault::Full);
        }
        let size = record(length);
        let left = self.ring.capacity - (self.head & (self.ring.capacity - 1));
        // SAFETY: `room` says the bytes are free, and the record does not cross
        // the end once the wrap mark is written.
        unsafe {
            if size > left {
                self.ring.data(self.head).cast::<u32>().write_volatile(WRAP);
                self.head += left;
            }
            let start = self.ring.data(self.head);
            start.cast::<u32>().write_volatile(length as u32);
            std::ptr::copy_nonoverlapping(first.as_ptr(), start.add(4), first.len());
            std::ptr::copy_nonoverlapping(second.as_ptr(), start.add(4 + first.len()), second.len());
        }
        self.head += size;
        self.ring.header().head.store(self.head, SeqCst);
        Ok(self.ring.header().sleeping.load(SeqCst) != 0)
    }

    pub fn close(&self, reason: u32) {
        self.ring.header().closed.store(reason, SeqCst);
    }

    pub fn beat(&self) {
        self.ring.header().beat.fetch_add(1, Relaxed);
    }

    pub fn set_state(&self, state: u32) {
        self.ring.header().state.store(state, SeqCst);
    }
}

pub struct Reader {
    ring: Ring,
    tail: u64,
}

impl Reader {
    pub fn new(map: Arc<Mapping>, offset: usize, capacity: usize) -> Reader {
        let ring = Ring::new(map, offset, capacity);
        let tail = ring.header().tail.load(Relaxed) & !7;
        Reader { ring, tail }
    }

    /// Copies the next record out. What is in `out` is a private copy: check
    /// it, never look at the ring for it again.
    pub fn pop(&mut self, out: &mut Vec<u8>, limit: usize) -> Result<bool, Fault> {
        loop {
            let head = self.ring.header().head.load(SeqCst);
            let mut ready = head.wrapping_sub(self.tail);
            if ready == 0 {
                return Ok(false);
            }
            if ready > self.ring.capacity || ready % 8 != 0 {
                return Err(Fault::Broken);
            }
            let left = self.ring.capacity - (self.tail & (self.ring.capacity - 1));
            // SAFETY: eight-byte aligned and inside the data area.
            let length = unsafe { self.ring.data(self.tail).cast::<u32>().read_volatile() };
            if length == WRAP {
                if left > ready {
                    return Err(Fault::Broken);
                }
                self.tail += left;
                ready -= left;
                self.ring.header().tail.store(self.tail, Release);
                if ready == 0 {
                    return Ok(false);
                }
                continue;
            }
            let length = length as usize;
            if length > limit || record(length) > ready || record(length) > left {
                return Err(Fault::Broken);
            }
            out.clear();
            out.reserve(length);
            // SAFETY: the record lies inside the data area (checked above).
            unsafe {
                std::ptr::copy_nonoverlapping(self.ring.data(self.tail).add(4), out.as_mut_ptr(), length);
                out.set_len(length);
            }
            self.tail += record(length);
            self.ring.header().tail.store(self.tail, Release);
            return Ok(true);
        }
    }

    pub fn waiting(&self) -> bool {
        self.ring.header().head.load(SeqCst) != self.tail
    }

    /// Call before waiting for the bell. False: something is there, do not wait.
    pub fn sleep(&self) -> bool {
        self.ring.header().sleeping.store(1, SeqCst);
        if self.waiting() {
            self.awake();
            false
        } else {
            true
        }
    }

    pub fn awake(&self) {
        self.ring.header().sleeping.store(0, SeqCst);
    }

    pub fn closed(&self) -> u32 {
        self.ring.header().closed.load(SeqCst)
    }

    pub fn beat(&self) -> u64 {
        self.ring.header().beat.load(Relaxed)
    }

    pub fn state(&self) -> u32 {
        self.ring.header().state.load(SeqCst)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::sys;

    fn pair(capacity: usize) -> (Writer, Reader, Arc<Mapping>) {
        let fd = sys::sealed_memory(HEADER + capacity).unwrap();
        let map = Arc::new(Mapping::new(&fd, HEADER + capacity).unwrap());
        (Writer::new(map.clone(), 0, capacity), Reader::new(map.clone(), 0, capacity), map)
    }

    #[test]
    fn records_keep_their_order_across_the_end() {
        let (mut writer, mut reader, _) = pair(256);
        let mut out = Vec::new();
        for round in 0..1000usize {
            let text = vec![round as u8; round % 90];
            writer.push(&text, b"!").unwrap();
            assert!(reader.pop(&mut out, 200).unwrap());
            assert_eq!(out.len(), text.len() + 1);
            assert_eq!(&out[..text.len()], &text[..]);
        }
        assert!(!reader.pop(&mut out, 200).unwrap());
    }

    #[test]
    fn a_full_ring_refuses_and_loses_nothing() {
        let (mut writer, mut reader, _) = pair(128);
        let mut count = 0;
        while writer.push(&[count; 20], b"").is_ok() {
            count += 1;
        }
        assert_eq!(writer.push(&[0; 20], b""), Err(Fault::Full));
        let mut out = Vec::new();
        for number in 0..count {
            assert!(reader.pop(&mut out, 64).unwrap());
            assert_eq!(out, [number; 20]);
        }
        assert!(!reader.pop(&mut out, 64).unwrap());
    }

    #[test]
    fn a_reader_trusts_nothing() {
        // Whatever a hostile writer puts in the ring, the reader answers with an
        // error or a record within the limit, and never reads outside.
        let mut seed = 0x1234_5678_9abc_def1u64;
        let mut next = move || {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed
        };
        for _ in 0..4000 {
            let (_writer, mut reader, map) = pair(256);
            // SAFETY: the test owns the mapping.
            unsafe {
                for offset in (0..256).step_by(8) {
                    let value = if next() % 3 == 0 { next() % 300 } else { next() };
                    map.address().add(HEADER + offset).cast::<u64>().write(value);
                }
                let head = if next() % 2 == 0 { next() % 512 / 8 * 8 } else { next() };
                map.address().cast::<u64>().write(head);
            }
            let mut out = Vec::new();
            for _ in 0..64 {
                match reader.pop(&mut out, 100) {
                    Ok(true) => assert!(out.len() <= 100),
                    _ => break,
                }
            }
        }
    }

    #[test]
    fn a_writer_trusts_no_tail() {
        let (mut writer, _reader, map) = pair(128);
        // SAFETY: the test owns the mapping; this is the reader's position.
        unsafe { map.address().add(LINE).cast::<u64>().write(1 << 40) };
        assert_eq!(writer.push(b"x", b""), Err(Fault::Broken));
    }
}
