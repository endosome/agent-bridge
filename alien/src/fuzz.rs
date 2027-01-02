//! Random and damaged input for every reader of bytes that somebody else wrote.
//! The ring's reader is fuzzed in ring.rs, the side's frames in side.rs and the
//! network's packets in net.rs. A panic is the failure: the release build ends
//! on one.

use crate::dialect::{Books, Read};
use crate::frame::{Head, Name};
use crate::lang::{Line, Tags, MAX_CHARS};
use crate::link::Join;

/// xorshift: the same bytes on every run.
pub struct Chance(pub u64);

impl Chance {
    pub fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }

    pub fn below(&mut self, limit: usize) -> usize {
        (self.next() % limit.max(1) as u64) as usize
    }

    pub fn bytes(&mut self, limit: usize) -> Vec<u8> {
        (0..self.below(limit)).map(|_| self.next() as u8).collect()
    }

    /// One of the templates, damaged: bytes changed, cut, doubled or added.
    pub fn damaged(&mut self, templates: &[Vec<u8>]) -> Vec<u8> {
        if self.below(5) == 0 {
            return self.bytes(200);
        }
        let mut out = templates[self.below(templates.len())].clone();
        for _ in 0..self.below(4) {
            let at = self.below(out.len() + 1);
            match self.below(5) {
                0 if at < out.len() => out[at] = self.next() as u8,
                1 => out.truncate(at),
                2 => out.insert(at, self.next() as u8),
                3 => out.extend_from_within(at..),
                4 => out.insert(at, [0xff, b' ', b'*', b',', b':', b'/', 0][self.below(7)]),
                _ => {}
            }
        }
        out
    }
}

#[test]
fn lines_phrases_and_frames() {
    let mut books = Books::default();
    books.load("farm", "from code\nup\t{p} is up {n} at {c}: {t}\n").unwrap();
    books.coin(Name::new("bob").unwrap(), "gg", "good {n}").unwrap();
    let templates: Vec<Vec<u8>> = [
        &b"bob !lint run ruff on src"[..],
        b"bob,carol ??ready/30 can you",
        b"* .x",
        b"hub +t \xff\x01\x0041\xff\x01\x05ab12cd",
        b"hub =q \xff\xfe\x00 4",
        b"hub =q text :tp 41 :up db 1 abcd rest of it ::x :gg 2",
        b"alien 1\n00ff\nbob\nabc\n0\n",
        &[36, 0, 1, 2, 3, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 9, 0, 0, 0, 0, 0, 0, 0, 9, 0, 0, 0, 0, 0, 0, 0],
    ]
    .iter()
    .map(|t| t.to_vec())
    .collect();
    let mut chance = Chance(0x2027);
    let mut tags = Tags::default();
    let speak = books.named("farm").unwrap();
    for _ in 0..200_000 {
        let bytes = chance.damaged(&templates);
        let _ = Head::decode(&bytes);
        if let Ok(line) = Line::parse(&bytes) {
            let from = Name::new(["bob", "carol", "hub"][chance.below(3)]).unwrap();
            let _ = tags.check(from, &line);
            tags.apply(from, &line);
            if books.valid(line.text) {
                for read in [Read::Long, Read::Short] {
                    let out = books.expand(line.text, read, MAX_CHARS).expect("valid text expands");
                    assert!(out.text.chars().count() <= MAX_CHARS);
                }
            }
        }
        let _ = books.valid(&bytes);
        let _ = books.expand(&bytes, Read::Long, 64);
        if let Ok(text) = std::str::from_utf8(&bytes) {
            let _ = Join::parse(text);
            let _ = books.encode(text, speak, &Default::default());
        }
    }
}
