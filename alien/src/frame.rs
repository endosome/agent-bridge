//! The one frame format of every gear, and the small encodings inside bodies.
//!
//!     length u16 | type u8 | from u8 | epoch u32 | number u64 | own u32 |
//!     sent u64 | stamped u64 | body
//!
//! `length` counts the body. `from`, `number` and `stamped` are the sequencer's.

use std::fmt;

pub const HEADER: usize = 36;
pub const MAX_BODY: usize = 20_000; // 4096 characters of four bytes, and a cargo note
pub const MAX_FRAME: usize = HEADER + MAX_BODY;
pub const MAX_AGENTS: usize = 8; // the hub included
pub const VERSION: &str = "1";

pub const LINE: u8 = 1;
pub const ROLE: u8 = 2;
pub const PULSE: u8 = 3;
pub const WELCOME: u8 = 4;
pub const RESET: u8 = 5;
pub const COIN: u8 = 6;
pub const PIN: u8 = 7;
pub const CARGO: u8 = 8; // a line that has a file beside it
pub const VERDICT: u8 = 9; // to one side only: its frame was refused

// Why a ring was given up.
pub const CLOSED_SLOW: u32 = 1;
pub const CLOSED_REPLACED: u32 = 2;
pub const CLOSED_BROKEN: u32 = 3;
pub const CLOSED_STOPPING: u32 = 4;

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Head {
    pub kind: u8,
    pub from: u8,
    pub epoch: u32,
    pub number: u64,
    pub own: u32,
    pub sent: u64,
    pub stamped: u64,
}

impl Head {
    pub fn encode(&self, body: usize) -> [u8; HEADER] {
        let mut out = [0u8; HEADER];
        out[0..2].copy_from_slice(&(body as u16).to_le_bytes());
        out[2] = self.kind;
        out[3] = self.from;
        out[4..8].copy_from_slice(&self.epoch.to_le_bytes());
        out[8..16].copy_from_slice(&self.number.to_le_bytes());
        out[16..20].copy_from_slice(&self.own.to_le_bytes());
        out[20..28].copy_from_slice(&self.sent.to_le_bytes());
        out[28..36].copy_from_slice(&self.stamped.to_le_bytes());
        out
    }

    /// None unless the record is exactly one frame.
    pub fn decode(record: &[u8]) -> Option<(Head, &[u8])> {
        if record.len() < HEADER || record.len() > MAX_FRAME {
            return None;
        }
        let mut reader = Bytes(record);
        let length = reader.u16()? as usize;
        let head = Head {
            kind: reader.u8()?,
            from: reader.u8()?,
            epoch: reader.u32()?,
            number: reader.u64()?,
            own: reader.u32()?,
            sent: reader.u64()?,
            stamped: reader.u64()?,
        };
        (reader.0.len() == length).then_some((head, reader.0))
    }
}

/// A name of an agent, a tag or a code: 1 to 16 of a-z, 0-9 and -.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Default)]
pub struct Name {
    length: u8,
    bytes: [u8; 16],
}

impl Name {
    pub fn new(text: &str) -> Option<Name> {
        Name::from_bytes(text.as_bytes())
    }

    pub fn from_bytes(text: &[u8]) -> Option<Name> {
        let allowed = |b: &u8| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'-';
        if text.is_empty() || text.len() > 16 || !text.iter().all(allowed) {
            return None;
        }
        let mut bytes = [0u8; 16];
        bytes[..text.len()].copy_from_slice(text);
        Some(Name { length: text.len() as u8, bytes })
    }

    pub fn as_str(&self) -> &str {
        // Only ASCII is ever stored.
        std::str::from_utf8(&self.bytes[..self.length as usize]).unwrap_or("")
    }

    pub fn is_empty(&self) -> bool {
        self.length == 0
    }

    /// May an agent be called this?
    pub fn for_agent(&self) -> bool {
        !matches!(self.as_str(), "hub" | "peer" | "side" | "note")
    }
}

impl fmt::Display for Name {
    fn fmt(&self, out: &mut fmt::Formatter) -> fmt::Result {
        out.pad(self.as_str())
    }
}

impl fmt::Debug for Name {
    fn fmt(&self, out: &mut fmt::Formatter) -> fmt::Result {
        out.write_str(self.as_str())
    }
}

/// Reads a body that may be anything at all.
pub struct Bytes<'a>(pub &'a [u8]);

impl<'a> Bytes<'a> {
    pub fn take(&mut self, count: usize) -> Option<&'a [u8]> {
        if self.0.len() < count {
            return None;
        }
        let (first, rest) = self.0.split_at(count);
        self.0 = rest;
        Some(first)
    }
    pub fn u8(&mut self) -> Option<u8> {
        Some(self.take(1)?[0])
    }
    pub fn u16(&mut self) -> Option<u16> {
        Some(u16::from_le_bytes(self.take(2)?.try_into().ok()?))
    }
    pub fn u32(&mut self) -> Option<u32> {
        Some(u32::from_le_bytes(self.take(4)?.try_into().ok()?))
    }
    pub fn u64(&mut self) -> Option<u64> {
        Some(u64::from_le_bytes(self.take(8)?.try_into().ok()?))
    }
    /// A length byte or two, then that many bytes of UTF-8.
    pub fn short(&mut self) -> Option<&'a str> {
        let length = self.u8()? as usize;
        std::str::from_utf8(self.take(length)?).ok()
    }
    pub fn long(&mut self) -> Option<&'a str> {
        let length = self.u16()? as usize;
        std::str::from_utf8(self.take(length)?).ok()
    }
    pub fn name(&mut self) -> Option<Name> {
        Name::new(self.short()?)
    }
}

pub fn put_short(out: &mut Vec<u8>, text: &str) {
    let text = &text.as_bytes()[..text.len().min(255)];
    out.push(text.len() as u8);
    out.extend_from_slice(text);
}

pub fn put_long(out: &mut Vec<u8>, text: &str) {
    let text = &text.as_bytes()[..text.len().min(u16::MAX as usize)];
    out.extend_from_slice(&(text.len() as u16).to_le_bytes());
    out.extend_from_slice(text);
}

// What a welcome is made of: the first byte of each of its frames.
pub const W_HELLO: u8 = 1;
pub const W_BOOK: u8 = 2;
pub const W_PHRASE: u8 = 3;
pub const W_PIN: u8 = 4;
pub const W_TAG: u8 = 5;
pub const W_END: u8 = 6;

// How sure a name is.
pub const MARK_KEY: u8 = 0;
pub const MARK_USER: u8 = 1;

// What a pulse says.
pub const GONE: u8 = 0;
pub const LISTENING: u8 = 1;
pub const BUSY: u8 = 2;

/// A piece of a file, on the cargo ring:
/// `transfer u32 | from u8 | flags u8 | offset u32 | total u32 | [to] | data`
pub const CARGO_HEADER: usize = 14;
pub const CARGO_FIRST: u8 = 1;
pub const CARGO_PIECE: usize = 32 * 1024;
pub const MAX_CARGO: usize = 4 << 20; // one file
pub const MAX_CARGO_RECORD: usize = CARGO_HEADER + 2 + 256 + CARGO_PIECE;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_frame_comes_back_as_it_was() {
        let head = Head { kind: LINE, from: 3, epoch: 9, number: 1 << 40, own: 7, sent: 5, stamped: 6 };
        let mut record = head.encode(3).to_vec();
        record.extend_from_slice(b"abc");
        assert_eq!(Head::decode(&record), Some((head, &b"abc"[..])));
        assert_eq!(Head::decode(&record[..record.len() - 1]), None);
        record.push(0);
        assert_eq!(Head::decode(&record), None);
    }

    #[test]
    fn names() {
        for good in ["a", "bob", "agent-7", "0123456789abcdef"] {
            assert_eq!(Name::new(good).unwrap().as_str(), good);
        }
        for bad in ["", "Bob", "a b", "0123456789abcdefg", "ü", "a_b"] {
            assert!(Name::new(bad).is_none(), "{bad}");
        }
    }
}
