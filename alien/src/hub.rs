//! The sequencer: one thread that gives each frame the next number and writes it
//! to every side. It never waits for a side: one that does not keep up is cut
//! off. Its loop touches memory only; files and stderr have a thread of their
//! own, and so has the network (`net.rs`).

use crate::dialect::{Books, SLANG};
use crate::frame::*;
use crate::lang::{Kind, Line, Tags};
use crate::link::{End, Join, CARGO as CARGO_RING, UP};
use crate::ring::Fault;
use crate::sys::{self, Poll};
use std::io::{self, Write};
use std::os::fd::AsRawFd;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, Sender};

const SILENCE_NS: u64 = 20_000_000_000; // without a beat a side is gone
pub const SPIN_NS: u64 = 200_000; // after traffic, before sleeping
const IDLE_NS: u64 = 50_000_000;
const MAX_PINS: usize = 64;
const JOIN_NS: u64 = 5_000_000_000;
/// The phrasebooks go into every welcome, which has to fit a ring.
const MAX_BOOK_BYTES: usize = 1 << 20;

const LISTENER: u64 = 100;
const BELL: u64 = 101;
const DOORBELL: u64 = 200; // plus a slot: that side has written
const PENDING: u64 = 1000; // plus a number

/// Something to write down, outside the sequencer's loop.
pub enum Note {
    Say(String),
    Slang(String),
}

/// Writes notes on a thread of its own.
pub fn writer(slang: Option<PathBuf>) -> Sender<Note> {
    let (send, receive) = std::sync::mpsc::channel::<Note>();
    std::thread::spawn(move || {
        if let Err(error) = crate::sys::drop_capabilities() {
            eprintln!("Cannot lay down this program's rights: {error}.");
            std::process::exit(1);
        }
        for note in receive {
            match note {
                Note::Say(text) => {
                    let _ = writeln!(io::stderr(), "{text}");
                }
                Note::Slang(line) => {
                    let Some(path) = &slang else { continue };
                    use std::os::unix::fs::OpenOptionsExt;
                    let saved = std::fs::OpenOptions::new()
                        .create(true)
                        .append(true)
                        .mode(0o600)
                        .open(path)
                        .and_then(|mut file| file.write_all(line.as_bytes()));
                    if saved.is_err() {
                        let _ = writeln!(io::stderr(), "Cannot save slang to {}.", path.display());
                    }
                }
            }
        }
    });
    send
}

/// A connection made inside this process: the hub's own side, or a remote agent.
pub struct Adopted {
    pub stream: UnixStream,
    pub join: Join,
    pub mark: u8,
}

/// Hands a connection to the sequencer from another thread.
#[derive(Clone)]
pub struct Door {
    send: Sender<Adopted>,
    bell: std::sync::Arc<std::os::fd::OwnedFd>,
}

impl Door {
    pub fn adopt(&self, adopted: Adopted) {
        if self.send.send(adopted).is_ok() {
            sys::ring_bell(&self.bell);
        }
    }
}

struct Peer {
    name: Name,
    mark: u8,
    end: End,
    instance: u64,
    cargo: bool,
    state: u8,
    since: u64,
    beat: (u64, u64), // the count and when it last changed
    broken: bool,     // to be cut off after this round
    reason: u32,
}

struct Pin {
    name: Name,
    value: String,
    by: Name,
}

/// A file on its way from one side to some others.
struct Transfer {
    from: u8,
    id: u32,
    to: u8, // one bit a slot
}

pub struct Hub {
    epoch: u32,
    number: u64,
    peers: [Option<Peer>; MAX_AGENTS],
    tags: Tags,
    pub books: Books,
    /// Never sleep: a core for the shortest wait.
    pub spin: bool,
    pins: Vec<Pin>,
    /// Names reached with a key; no process on this machine may take one.
    pub keyed: Vec<Name>,
    seen: Vec<(Name, u64, u32)>, // name, instance, the last number of its own
    met: Vec<Name>,
    transfers: Vec<Transfer>,
    listener: Option<UnixListener>,
    token: String,
    pending: Vec<(u64, UnixStream, u64)>,
    next_pending: u64,
    poll: Poll,
    bell: std::sync::Arc<std::os::fd::OwnedFd>,
    door: Sender<Adopted>,
    adopted: Receiver<Adopted>,
    notes: Sender<Note>,
    frame: Vec<u8>,
    chunk: Vec<u8>,
    stopping: std::sync::Arc<std::sync::atomic::AtomicBool>,
}

impl Hub {
    pub fn new(listener: Option<UnixListener>, token: String, books: Books, notes: Sender<Note>) -> io::Result<Hub> {
        let size: usize = books
            .books()
            .flat_map(|book| book.phrases.iter().flatten())
            .map(|phrase| phrase.sentence.len() + 40)
            .sum();
        if size > MAX_BOOK_BYTES {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "The dialects are too large."));
        }
        let (door, adopted) = std::sync::mpsc::channel();
        let poll = Poll::new()?;
        let bell = std::sync::Arc::new(sys::eventfd()?);
        poll.add(bell.as_raw_fd(), BELL)?;
        if let Some(listener) = &listener {
            listener.set_nonblocking(true)?;
            poll.add(listener.as_raw_fd(), LISTENER)?;
        }
        Ok(Hub {
            // Never zero, which a side uses for "no session yet".
            epoch: (sys::random_u64() as u32).max(1),
            number: 0,
            peers: Default::default(),
            tags: Tags::default(),
            books,
            spin: false,
            pins: Vec::with_capacity(MAX_PINS),
            keyed: Vec::new(),
            seen: Vec::new(),
            met: Vec::new(),
            transfers: Vec::new(),
            listener,
            token,
            pending: Vec::new(),
            next_pending: PENDING,
            poll,
            bell,
            door,
            adopted,
            notes,
            frame: Vec::with_capacity(MAX_FRAME),
            chunk: Vec::with_capacity(MAX_CARGO_RECORD),
            stopping: Default::default(),
        })
    }

    pub fn door(&self) -> Door {
        Door { send: self.door.clone(), bell: self.bell.clone() }
    }

    /// Setting the flag and ringing the bell ends the loop.
    pub fn stopper(&self) -> (std::sync::Arc<std::sync::atomic::AtomicBool>, std::sync::Arc<std::os::fd::OwnedFd>) {
        (self.stopping.clone(), self.bell.clone())
    }

    fn say(&self, text: String) {
        let _ = self.notes.send(Note::Say(text));
    }

    /// Runs until stopped.
    pub fn run(mut self) {
        let mut ready = Vec::with_capacity(64);
        let (mut last_work, mut polled, mut swept, mut beaten) = (sys::now_ns(), 0, 0, 0);
        while !self.stopping.load(std::sync::atomic::Ordering::SeqCst) {
            let worked = self.turn();
            let now = sys::now_ns();
            if worked {
                last_work = now;
            }
            if now - swept > 2_000_000 {
                swept = now;
                self.pulses(now);
                self.cut_broken();
            }
            if now - beaten > 1_000_000_000 {
                beaten = now;
                self.beats(now);
            }
            if self.spin || worked || now - last_work < SPIN_NS {
                // Busy or just busy: joins and hang-ups are still looked after.
                if now - polled > 1_000_000 {
                    polled = now;
                    self.events(0, &mut ready);
                }
                if !worked {
                    std::hint::spin_loop();
                }
                continue;
            }
            let quiet = self.peers.iter().flatten().fold(true, |quiet, peer| peer.end.sleep() && quiet);
            if quiet {
                polled = now;
                self.events(IDLE_NS, &mut ready);
                // Woken: spin again, there may be more on the way.
                if !ready.is_empty() {
                    last_work = sys::now_ns();
                }
            }
            for peer in self.peers.iter().flatten() {
                peer.end.awake();
            }
        }
        // What the sides have already written still goes out.
        self.drain_rings();
        for peer in self.peers.iter_mut().flatten() {
            peer.end.out.close(CLOSED_STOPPING);
            peer.end.ring_other();
        }
    }

    /// Takes what is in the rings, but no more than a ring holds: a side that
    /// keeps writing must not keep the hub from everyone else.
    fn drain_rings(&mut self) {
        for _ in 0..UP / HEADER / 32 + 1 {
            if !self.turn() {
                break;
            }
        }
    }

    /// One round over the rings. True if there was anything.
    fn turn(&mut self) -> bool {
        let mut worked = false;
        for slot in 0..MAX_AGENTS {
            for _ in 0..32 {
                let Some(peer) = self.peers[slot].as_mut() else { break };
                if peer.broken {
                    break;
                }
                let mut frame = std::mem::take(&mut self.frame);
                let got = peer.end.receive(&mut frame);
                let more = match got {
                    Ok(true) => {
                        self.process(slot, &frame);
                        worked = true;
                        true
                    }
                    Ok(false) => false,
                    Err(_) => {
                        self.spoil(slot, CLOSED_BROKEN);
                        false
                    }
                };
                self.frame = frame;
                if !more {
                    break;
                }
            }
            worked |= self.forward_cargo(slot, 4);
        }
        worked
    }

    fn spoil(&mut self, slot: usize, reason: u32) {
        if let Some(peer) = self.peers[slot].as_mut() {
            if !peer.broken {
                peer.broken = true;
                peer.reason = reason;
            }
        }
    }

    fn cut_broken(&mut self) {
        for slot in 0..MAX_AGENTS {
            let Some(peer) = &self.peers[slot] else { continue };
            if !peer.broken {
                continue;
            }
            let (name, reason) = (peer.name, peer.reason);
            match reason {
                CLOSED_SLOW => self.say(format!("{name} does not keep up. Its connection is dropped.")),
                CLOSED_BROKEN => self.say(format!("{name} broke the ring. Its connection is dropped.")),
                _ => {}
            }
            self.drop_peer(slot, reason);
        }
    }

    fn drop_peer(&mut self, slot: usize, reason: u32) {
        let Some(peer) = self.peers[slot].take() else { return };
        peer.end.out.close(reason);
        peer.end.ring_other();
        self.poll.remove(peer.end.stream.as_raw_fd());
        self.poll.remove(peer.end.bell.as_raw_fd());
        let _ = peer.end.stream.shutdown(std::net::Shutdown::Both);
        self.transfers.retain(|transfer| transfer.from as usize != slot);
        for transfer in &mut self.transfers {
            transfer.to &= !(1 << slot);
        }
        if reason != CLOSED_REPLACED {
            self.pulse(slot, peer.name, peer.mark, GONE);
        }
    }

    /// To every side. The sequencer's order is this order.
    fn broadcast(&mut self, head: Head, body: &[u8]) {
        for peer in self.peers.iter_mut().flatten() {
            if peer.broken {
                continue;
            }
            if let Err(fault) = peer.end.send(&head, body) {
                peer.broken = true;
                peer.reason = if fault == Fault::Full { CLOSED_SLOW } else { CLOSED_BROKEN };
            }
        }
    }

    fn unnumbered(&self, kind: u8, from: u8) -> Head {
        Head { kind, from, epoch: self.epoch, stamped: sys::now_ns(), ..Head::default() }
    }

    fn numbered(&mut self, kind: u8, from: u8) -> Head {
        self.number += 1;
        Head { number: self.number, ..self.unnumbered(kind, from) }
    }

    fn pulse(&mut self, slot: usize, name: Name, mark: u8, state: u8) {
        let mut body = [0u8; 20];
        let length = name.as_str().len();
        body[0] = state;
        body[1] = mark;
        body[2] = length as u8;
        body[3..3 + length].copy_from_slice(name.as_str().as_bytes());
        let head = self.unnumbered(PULSE, slot as u8);
        self.broadcast(head, &body[..3 + length]);
    }

    fn pulses(&mut self, now: u64) {
        for slot in 0..MAX_AGENTS {
            let Some(peer) = self.peers[slot].as_mut() else { continue };
            let state = if peer.end.input.state() == LISTENING as u32 { LISTENING } else { BUSY };
            if state != peer.state {
                peer.state = state;
                peer.since = now;
                let (name, mark) = (peer.name, peer.mark);
                self.pulse(slot, name, mark, state);
            }
        }
    }

    fn beats(&mut self, now: u64) {
        for slot in 0..MAX_AGENTS {
            let Some(peer) = self.peers[slot].as_mut() else { continue };
            peer.end.out.beat();
            let count = peer.end.input.beat();
            if count != peer.beat.0 {
                peer.beat = (count, now);
            } else if now - peer.beat.1 > SILENCE_NS {
                let name = peer.name;
                self.say(format!("{name} has stopped answering."));
                self.spoil(slot, CLOSED_SLOW);
            }
        }
        self.pending.retain(|(_, stream, since)| {
            let keep = now - since < JOIN_NS;
            if !keep {
                self.poll.remove(stream.as_raw_fd());
            }
            keep
        });
    }

    fn events(&mut self, timeout: u64, ready: &mut Vec<(u64, u32)>) {
        self.poll.wait(timeout, ready);
        for index in 0..ready.len() {
            let token = ready[index].0;
            match token {
                BELL => {
                    sys::silence_bell(&self.bell);
                    while let Ok(adopted) = self.adopted.try_recv() {
                        self.admit(adopted.stream, adopted.join, adopted.mark);
                    }
                }
                LISTENER => self.knock(),
                bell if (DOORBELL..DOORBELL + MAX_AGENTS as u64).contains(&bell) => {
                    if let Some(peer) = &self.peers[(bell - DOORBELL) as usize] {
                        sys::silence_bell(&peer.end.bell);
                    }
                }
                slot if (slot as usize) < MAX_AGENTS => {
                    let slot = slot as usize;
                    if self.peers[slot].as_ref().is_some_and(|peer| peer.end.hung_up()) {
                        // What it wrote before it went is still taken.
                        self.drain_rings();
                        if self.peers[slot].is_some() {
                            self.drop_peer(slot, CLOSED_STOPPING);
                        }
                    }
                }
                waiting => self.greet(waiting),
            }
        }
    }

    fn knock(&mut self) {
        let Some(listener) = &self.listener else { return };
        while let Ok((stream, _)) = listener.accept() {
            // Another user cannot even reach the socket; this is the second lock.
            if !matches!(sys::peer_uid(&stream), Ok(uid) if uid == sys::uid()) {
                continue;
            }
            if self.pending.len() >= 16 || stream.set_nonblocking(true).is_err() {
                continue;
            }
            self.next_pending += 1;
            if self.poll.add(stream.as_raw_fd(), self.next_pending).is_ok() {
                self.pending.push((self.next_pending, stream, sys::now_ns()));
            }
        }
    }

    fn greet(&mut self, token: u64) {
        let Some(index) = self.pending.iter().position(|(number, ..)| *number == token) else { return };
        let (_, stream, _) = self.pending.swap_remove(index);
        self.poll.remove(stream.as_raw_fd());
        let mut request = [0u8; 300];
        let Ok(length) = io::Read::read(&mut &stream, &mut request) else { return };
        let Ok(text) = std::str::from_utf8(&request[..length]) else { return };
        let refusal = match Join::parse(text) {
            Err(reason) => reason,
            Ok((_, token)) if token != self.token => "Wrong token.",
            Ok((join, _)) => match Name::new(&join.name) {
                Some(name) if name.for_agent() && !self.keyed.contains(&name) => {
                    self.admit(stream, join, MARK_USER);
                    return;
                }
                Some(_) => "That name is taken by the hub or by a key. Pick another.",
                None => "A name is 1 to 16 of a-z, 0-9 and -.",
            },
        };
        let _ = (&stream).write_all(format!("no\n{refusal}\n").as_bytes());
    }

    fn admit(&mut self, stream: UnixStream, join: Join, mark: u8) {
        let Some(name) = Name::new(&join.name) else { return };
        let held = self.peers.iter().position(|peer| peer.as_ref().is_some_and(|p| p.name == name));
        if let Some(slot) = held {
            let same = self.peers[slot].as_ref().is_some_and(|peer| peer.instance == join.instance);
            if !same {
                self.say(format!("Another process joined as {name}. The older one is cut off."));
            }
            self.drop_peer(slot, if same { CLOSED_STOPPING } else { CLOSED_REPLACED });
        }
        // The hub's own side is always first.
        let free = if name.as_str() == "hub" {
            self.peers[0].is_none().then_some(0)
        } else {
            (1..MAX_AGENTS).find(|&slot| self.peers[slot].is_none())
        };
        let Some(slot) = free else {
            let _ = (&stream).write_all(
                format!("no\nAt most {MAX_AGENTS} agents, the hub included.\n").as_bytes(),
            );
            return;
        };
        let Ok(end) = End::accept(stream, slot as u8) else { return };
        let watched = self.poll.add(end.stream.as_raw_fd(), slot as u64);
        if watched.and_then(|_| self.poll.add(end.bell.as_raw_fd(), DOORBELL + slot as u64)).is_err() {
            return;
        }
        // A new process numbers its frames from the start.
        match self.seen.iter_mut().find(|(seen, ..)| *seen == name) {
            Some(entry) if entry.1 != join.instance => *entry = (name, join.instance, 0),
            Some(_) => {}
            None => self.seen.push((name, join.instance, 0)),
        }
        let again = self.met.contains(&name);
        if !again {
            self.met.push(name);
        }
        let now = sys::now_ns();
        self.peers[slot] = Some(Peer {
            name,
            mark,
            end,
            instance: join.instance,
            cargo: join.cargo,
            state: BUSY,
            since: now,
            beat: (0, now),
            broken: false,
            reason: 0,
        });
        self.welcome(slot);
        // Every join resets what the others know of this sender's role.
        let mut body = vec![mark, again as u8];
        put_short(&mut body, name.as_str());
        let head = self.numbered(RESET, slot as u8);
        for (other, peer) in self.peers.iter_mut().enumerate() {
            let Some(peer) = peer else { continue };
            if other != slot && !peer.broken && peer.end.send(&head, &body).is_err() {
                peer.broken = true;
                peer.reason = CLOSED_SLOW;
            }
        }
    }

    fn welcome(&mut self, slot: usize) {
        let now = sys::now_ns();
        let head = self.unnumbered(WELCOME, slot as u8);
        let mut parts: Vec<Vec<u8>> = Vec::new();

        let mut hello = vec![W_HELLO, slot as u8];
        let mut present: Vec<(u8, u8, u8, u64, Name)> = self
            .peers
            .iter()
            .enumerate()
            .filter_map(|(other, peer)| {
                let peer = peer.as_ref()?;
                let since = (now - peer.since) / 1_000_000;
                Some((other as u8, peer.mark, peer.state, since, peer.name))
            })
            .collect();
        for &name in &self.keyed {
            if !present.iter().any(|entry| entry.4 == name) {
                present.push((0xff, MARK_KEY, GONE, 0, name));
            }
        }
        hello.push(present.len() as u8);
        for (other, mark, state, since, name) in present {
            hello.extend_from_slice(&[other, mark, state]);
            hello.extend_from_slice(&since.to_le_bytes());
            put_short(&mut hello, name.as_str());
        }
        parts.push(hello);

        for book in self.books.books() {
            if book.id != SLANG {
                let mut part = vec![W_BOOK, book.id, book.parent.unwrap_or(0xff)];
                put_short(&mut part, &book.name);
                parts.push(part);
            }
            for (number, phrase) in book.phrases.iter().enumerate() {
                let Some(phrase) = phrase else { continue };
                let mut part = vec![W_PHRASE, book.id, number as u8];
                put_short(&mut part, phrase.code.as_str());
                put_short(&mut part, phrase.coiner.as_str());
                put_long(&mut part, &phrase.sentence);
                parts.push(part);
            }
        }
        for pin in &self.pins {
            let mut part = vec![W_PIN];
            put_short(&mut part, pin.by.as_str());
            put_short(&mut part, pin.name.as_str());
            put_long(&mut part, &pin.value);
            parts.push(part);
        }
        for tag in self.tags.entries_oldest_first() {
            let kind = match tag.kind {
                Kind::Ask => 0,
                Kind::Task => 1,
                Kind::Fyi => 2,
            };
            let mut part = vec![W_TAG, kind, tag.closed as u8];
            part.extend_from_slice(&tag.lines.to_le_bytes());
            put_short(&mut part, tag.name.as_str());
            put_short(&mut part, tag.asker.as_str());
            put_short(&mut part, tag.claimed.as_str());
            let mut to = String::new();
            tag.to.write(&mut to);
            put_short(&mut part, &to);
            parts.push(part);
        }
        parts.push(vec![W_END]);

        let Some(peer) = self.peers[slot].as_mut() else { return };
        for part in &parts {
            if peer.end.send(&head, part).is_err() {
                peer.broken = true;
                peer.reason = CLOSED_SLOW;
                break;
            }
        }
    }

    /// To one side: its frame of number `own` was not taken.
    fn refuse(&mut self, slot: usize, own: u32, why: &str) {
        let mut body = Vec::with_capacity(why.len() + 8);
        body.extend_from_slice(&own.to_le_bytes());
        body.extend_from_slice(why.as_bytes());
        let head = self.unnumbered(VERDICT, slot as u8);
        if let Some(peer) = self.peers[slot].as_mut() {
            if peer.end.send(&head, &body).is_err() {
                peer.broken = true;
                peer.reason = CLOSED_SLOW;
            }
        }
    }

    fn process(&mut self, slot: usize, record: &[u8]) {
        let Some((head, body)) = Head::decode(record) else {
            return self.spoil(slot, CLOSED_BROKEN);
        };
        let Some(peer) = &self.peers[slot] else { return };
        let name = peer.name;
        // A number seen before is a copy, and is never sequenced twice.
        match self.seen.iter_mut().find(|(seen, ..)| *seen == name) {
            Some(entry) if head.own > entry.2 => entry.2 = head.own,
            _ => return,
        }
        // Whatever the sender wrote in `from` and `number` is dropped.
        match head.kind {
            LINE | CARGO => {
                let text = if head.kind == CARGO {
                    // Its bytes were all written before it: pass them on first.
                    self.forward_cargo(slot, CARGO_RING / CARGO_PIECE + 1);
                    body.get(CARGO_NOTE..)
                } else {
                    Some(body)
                };
                let line = text.and_then(|text| Line::parse(text).ok());
                let Some(line) = line.filter(|line| self.books.valid(line.text)) else {
                    return self.refuse(slot, head.own, "The hub cannot read the line.");
                };
                self.tags.apply(name, &line);
                self.send_on(head, slot, body);
            }
            ROLE => {
                if body.len() <= 32 && body.starts_with(b"!role ") {
                    self.send_on(head, slot, body);
                }
            }
            COIN => {
                let mut reader = Bytes(body);
                let (Some(code), Some(sentence)) = (reader.short(), reader.long()) else {
                    return self.refuse(slot, head.own, "Not a phrase.");
                };
                match self.books.coin(name, code, sentence) {
                    Err(why) => self.refuse(slot, head.own, &why),
                    Ok(number) => {
                        let mut out = vec![number];
                        put_short(&mut out, code);
                        put_long(&mut out, sentence);
                        let _ = self.notes.send(Note::Slang(format!("# by {name}\n{code}\t{sentence}\n")));
                        self.send_on(head, slot, &out);
                    }
                }
            }
            PIN => {
                let mut reader = Bytes(body);
                let (Some(pin), Some(value)) = (reader.name(), reader.long()) else {
                    return self.refuse(slot, head.own, "A pin's name is 1 to 16 of a-z, 0-9 and -.");
                };
                if value.chars().count() > crate::dialect::MAX_SENTENCE {
                    return self.refuse(slot, head.own, "A pin holds at most 200 characters.");
                }
                let full = self.pins.len() >= MAX_PINS;
                match self.pins.iter_mut().find(|old| old.name == pin) {
                    Some(old) if old.by != name => {
                        let why = format!("{pin} was pinned by {}; only they replace it.", old.by);
                        return self.refuse(slot, head.own, &why);
                    }
                    Some(old) => old.value = value.to_string(),
                    None if full => {
                        return self.refuse(slot, head.own, "The board is full: 64 pins.");
                    }
                    None => self.pins.push(Pin { name: pin, value: value.to_string(), by: name }),
                }
                self.send_on(head, slot, body);
            }
            _ => {}
        }
    }

    /// Numbers a sender's frame and gives it to everyone, the sender included.
    fn send_on(&mut self, theirs: Head, slot: usize, body: &[u8]) {
        let mut head = self.numbered(theirs.kind, slot as u8);
        head.own = theirs.own;
        head.sent = theirs.sent;
        self.broadcast(head, body);
    }

    /// Passes on up to `pieces` pieces of files. A reader without room for one
    /// loses that file, never the sender's other lines.
    fn forward_cargo(&mut self, slot: usize, pieces: usize) -> bool {
        let mut worked = false;
        for _ in 0..pieces {
            let Some(peer) = self.peers[slot].as_mut() else { break };
            if peer.broken {
                break;
            }
            let mut chunk = std::mem::take(&mut self.chunk);
            let got = peer.end.receive_cargo(&mut chunk);
            match got {
                Ok(true) => {
                    worked = true;
                    self.route_cargo(slot, &mut chunk);
                }
                Ok(false) => {}
                Err(_) => self.spoil(slot, CLOSED_BROKEN),
            }
            self.chunk = chunk;
            if !matches!(got, Ok(true)) {
                break;
            }
        }
        worked
    }

    fn route_cargo(&mut self, slot: usize, chunk: &mut [u8]) {
        if chunk.len() < CARGO_HEADER {
            return;
        }
        chunk[4] = slot as u8; // whatever the sender wrote
        let id = u32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]);
        if chunk[5] & CARGO_FIRST != 0 {
            let mut reader = Bytes(&chunk[CARGO_HEADER..]);
            let Some(to) = reader.long().and_then(|to| crate::lang::To::parse(to.as_bytes())) else { return };
            let mut mask = 0u8;
            for (other, peer) in self.peers.iter().enumerate() {
                if peer.as_ref().is_some_and(|p| other != slot && p.cargo && to.has(p.name)) {
                    mask |= 1 << other;
                }
            }
            self.transfers.retain(|t| !(t.from as usize == slot && t.id == id));
            if self.transfers.len() >= 32 {
                self.transfers.remove(0);
            }
            self.transfers.push(Transfer { from: slot as u8, id, to: mask });
        }
        let Some(transfer) = self.transfers.iter_mut().find(|t| t.from as usize == slot && t.id == id) else {
            return;
        };
        for (other, peer) in self.peers.iter_mut().enumerate() {
            let Some(peer) = peer else { continue };
            if transfer.to & (1 << other) != 0 && peer.end.send_cargo(chunk, b"").is_err() {
                transfer.to &= !(1 << other);
            }
        }
    }
}

/// What comes before the line in a CARGO frame: `transfer u32 | size u32 |
/// sha-256`.
pub const CARGO_NOTE: usize = 40;
