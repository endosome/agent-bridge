//! One end of a connection: four rings in one piece of sealed memory, two
//! doorbells and the socket the descriptors came over. The hub's peers, a side
//! and the network pumps all hold one.
//!
//! Each way has a ring for frames in order and a ring for cargo bytes only.

use crate::frame::{Head, MAX_CARGO_RECORD, MAX_FRAME};
use crate::ring::{Fault, Reader, Writer, HEADER};
use crate::sys::{self, Mapping};
use std::io;
use std::os::fd::{AsRawFd, OwnedFd};
use std::os::unix::net::UnixStream;
use std::sync::Arc;

pub const UP: usize = 256 << 10; // side to hub
pub const DOWN: usize = 2 << 20; // hub to side; a welcome must fit
pub const CARGO: usize = 8 << 20;
const SIZE: usize = 4 * HEADER + UP + DOWN + 2 * CARGO;
const OFFSETS: [(usize, usize); 4] = [
    (0, UP),
    (HEADER + UP, DOWN),
    (2 * HEADER + UP + DOWN, CARGO),
    (3 * HEADER + UP + DOWN + CARGO, CARGO),
];

pub struct End {
    pub out: Writer,
    pub out_cargo: Writer,
    pub input: Reader,
    pub input_cargo: Reader,
    pub bell: OwnedFd,  // this end sleeps on it
    other: OwnedFd,     // and rings this one
    pub stream: UnixStream,
}

impl End {
    fn over(memory: &OwnedFd, hub: bool, bell: OwnedFd, other: OwnedFd, stream: UnixStream) -> io::Result<End> {
        let map = Arc::new(Mapping::new(memory, SIZE)?);
        let [up, down, up_cargo, down_cargo] = OFFSETS;
        let (to, from, to_cargo, from_cargo) =
            if hub { (down, up, down_cargo, up_cargo) } else { (up, down, up_cargo, down_cargo) };
        if hub {
            map.lock(0, 2 * HEADER + UP + DOWN);
        }
        Ok(End {
            out: Writer::new(map.clone(), to.0, to.1),
            out_cargo: Writer::new(map.clone(), to_cargo.0, to_cargo.1),
            input: Reader::new(map.clone(), from.0, from.1),
            input_cargo: Reader::new(map, from_cargo.0, from_cargo.1),
            bell,
            other,
            stream,
        })
    }

    /// The hub's side of a join: makes the rings and hands them over with the
    /// answer.
    pub fn accept(stream: UnixStream, slot: u8) -> io::Result<End> {
        let memory = sys::sealed_memory(SIZE)?;
        let (mine, theirs) = (sys::eventfd()?, sys::eventfd()?);
        let answer = format!("ok\n{slot}\n");
        sys::send_with_fds(
            &stream,
            answer.as_bytes(),
            &[memory.as_raw_fd(), theirs.as_raw_fd(), mine.as_raw_fd()],
        )?;
        stream.set_nonblocking(true)?;
        End::over(&memory, true, mine, theirs, stream)
    }

    /// The other side of `accept`: the answer to a join, read from the stream.
    /// `Ok(Err(reason))` is a refusal.
    pub fn joined(stream: &UnixStream) -> io::Result<Result<(u8, End), String>> {
        let mut answer = [0u8; 600];
        let (length, mut fds) = sys::receive_with_fds(stream, &mut answer)?;
        if length == 0 {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        let text = String::from_utf8_lossy(&answer[..length]).into_owned();
        let mut lines = text.lines();
        let invalid = || io::Error::new(io::ErrorKind::InvalidData, "not an alien hub");
        match lines.next() {
            Some("no") => Ok(Err(lines.next().unwrap_or("refused").chars().take(300).collect())),
            Some("ok") if fds.len() == 3 => {
                let slot = lines.next().and_then(|n| n.parse().ok()).ok_or_else(invalid)?;
                let other = fds.pop().ok_or_else(invalid)?;
                let bell = fds.pop().ok_or_else(invalid)?;
                let memory = fds.pop().ok_or_else(invalid)?;
                let stream = stream.try_clone()?;
                stream.set_nonblocking(true)?;
                Ok(Ok((slot, End::over(&memory, false, bell, other, stream)?)))
            }
            _ => Err(invalid()),
        }
    }

    /// Publishes a frame and wakes the other end if it sleeps.
    pub fn send(&mut self, head: &Head, body: &[u8]) -> Result<(), Fault> {
        if self.out.push(&head.encode(body.len()), body)? {
            sys::ring_bell(&self.other);
        }
        Ok(())
    }

    pub fn send_cargo(&mut self, header: &[u8], data: &[u8]) -> Result<(), Fault> {
        if self.out_cargo.push(header, data)? {
            sys::ring_bell(&self.other);
        }
        Ok(())
    }

    pub fn ring_other(&self) {
        sys::ring_bell(&self.other);
    }

    pub fn receive(&mut self, out: &mut Vec<u8>) -> Result<bool, Fault> {
        self.input.pop(out, MAX_FRAME)
    }

    pub fn receive_cargo(&mut self, out: &mut Vec<u8>) -> Result<bool, Fault> {
        self.input_cargo.pop(out, MAX_CARGO_RECORD)
    }

    /// Call before waiting. False: something is there already.
    pub fn sleep(&self) -> bool {
        let frames = self.input.sleep();
        let cargo = self.input_cargo.sleep();
        frames && cargo
    }

    pub fn awake(&self) {
        self.input.awake();
        self.input_cargo.awake();
    }

    /// Has the other end closed the socket? Nothing else is ever said on it.
    pub fn hung_up(&self) -> bool {
        let mut byte = [0u8; 1];
        match io::Read::read(&mut &self.stream, &mut byte) {
            Ok(0) => true,
            Ok(_) => false,
            Err(error) => error.kind() != io::ErrorKind::WouldBlock,
        }
    }
}

/// What a side says when it joins.
pub struct Join {
    pub name: String,
    pub instance: u64,
    pub cargo: bool, // takes files
}

impl Join {
    pub fn request(&self, token: &str) -> String {
        format!("alien {}\n{token}\n{}\n{:x}\n{}\n", crate::frame::VERSION, self.name, self.instance, self.cargo as u8)
    }

    /// The request and its token, or why it cannot be read.
    pub fn parse(text: &str) -> Result<(Join, &str), &'static str> {
        let mut lines = text.split('\n');
        match lines.next() {
            Some(first) if first == format!("alien {}", crate::frame::VERSION) => {}
            Some(first) if first.starts_with("alien ") => {
                return Err("This hub uses another version of the format. Run the same revision on every side.")
            }
            _ => return Err("Not an alien join."),
        }
        let mut next = || lines.next().ok_or("Incomplete join.");
        let token = next()?;
        let name = next()?.to_string();
        let instance = u64::from_str_radix(next()?, 16).map_err(|_| "Bad join.")?;
        let cargo = next()? == "1";
        Ok((Join { name, instance, cargo }, token))
    }
}
