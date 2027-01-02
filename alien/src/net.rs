//! Gear 2: between machines, over encrypted UDP. The encryption is WireGuard's
//! protocol from the `boringtun` library; each packet of ours travels inside a
//! minimal IPv4 header, which is what that protocol carries.
//!
//! On top, delivery as Aeron does it: numbered packets in two lanes (frames and
//! cargo), a receiver that asks again for a gap, and a status that carries the
//! highest number sent, so that a lost last packet is noticed.
//!
//! Both ends are the same pump: records from one ring go out, records that
//! arrive go into another. At the hub the pump is a side to the sequencer; on
//! the other machine it is the hub to the side.
//!
//! With `--udp` given twice there are two paths, as the A and B lines of an
//! exchange: each sealed packet goes out on both, and the first copy to arrive
//! counts. The tunnel's own counter refuses the second.
//!
//! With `--xdp` the same datagrams go past the kernel: see `xdp.rs`.

use crate::frame::*;
use crate::hub::{Adopted, Door, SPIN_NS};
use crate::link::{End, Join};
use crate::ring::Fault;
use crate::side::Connector;
use crate::sys::{self, Poll};
use crate::xdp::{self, Hop, Xdp};
use boringtun::noise::{handshake::parse_handshake_anon, Packet, Tunn, TunnResult};
use boringtun::x25519::{PublicKey, StaticSecret};
use std::collections::{BTreeMap, VecDeque};
use std::io::{self, Write};
use std::net::{IpAddr, SocketAddr, SocketAddrV4, ToSocketAddrs, UdpSocket};
use std::os::fd::{AsRawFd, OwnedFd, RawFd};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender};
use std::sync::{Arc, Mutex};

const PAYLOAD: usize = 1160; // fits a 1280-byte path with every header
const WINDOW: u64 = 128; // packets on the way in one lane
const SILENCE_NS: u64 = 20_000_000_000;
const ACK_AFTER: u32 = 32;
pub const PATHS: usize = 2;
const PROBE_NS: u64 = 500_000_000;
const PATH_SILENCE_NS: u64 = 3_000_000_000;
const HOP_NS: u64 = 2_000_000_000; // how long a hardware address is believed

const HELLO: u8 = 1;
const DATA: u8 = 2;
const STATUS: u8 = 3;
const BYE: u8 = 4;
const WELCOME_PACKET: u8 = 5;
const PATH: u8 = 6; // sent on one path alone: proves where the peer is on it
const FIRST: u8 = 1;
const LAST: u8 = 2;
const PACKET_HEAD: usize = 20;
const IP_HEAD: usize = 20;

// ---- keys ------------------------------------------------------------------

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn unhex(text: &str) -> Option<[u8; 32]> {
    if text.len() != 64 || !text.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let mut out = [0u8; 32];
    for (index, byte) in out.iter_mut().enumerate() {
        *byte = u8::from_str_radix(text.get(index * 2..index * 2 + 2)?, 16).ok()?;
    }
    Some(out)
}

pub fn public_key(text: &str) -> Result<[u8; 32], String> {
    text.strip_prefix("alien:")
        .and_then(unhex)
        .ok_or_else(|| "Invalid key. Expected alien: and 64 hex digits, as alien genkey prints.".into())
}

fn key_path() -> Result<PathBuf, String> {
    if let Some(path) = std::env::var_os("AGENT_BRIDGE_ALIEN_KEY") {
        return Ok(PathBuf::from(path));
    }
    let home = std::env::var_os("HOME").ok_or("No $HOME for the key file.")?;
    Ok(PathBuf::from(home).join(".config/agent-bridge/alien-key"))
}

fn private_key() -> Result<StaticSecret, String> {
    use std::os::unix::fs::MetadataExt;
    let path = key_path()?;
    let meta = std::fs::metadata(&path).map_err(|_| "No key yet. Make one with: alien genkey".to_string())?;
    if meta.uid() != sys::uid() || meta.mode() & 0o077 != 0 {
        return Err(format!("{} must be yours alone (mode 0600).", path.display()));
    }
    let text = std::fs::read_to_string(&path).map_err(|e| e.to_string())?;
    let bytes = unhex(text.trim()).ok_or_else(|| format!("{} is not a key.", path.display()))?;
    Ok(StaticSecret::from(bytes))
}

/// Makes the key once and prints its public half.
pub fn genkey() -> Result<i32, String> {
    let path = key_path()?;
    if !path.exists() {
        if let Some(parent) = path.parent() {
            std::fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(parent)
                .map_err(|e| format!("Cannot make {}: {e}.", parent.display()))?;
        }
        let mut bytes = [0u8; 32];
        sys::random(&mut bytes).map_err(|e| e.to_string())?;
        std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&path)
            .and_then(|mut file| writeln!(file, "{}", hex(&bytes)))
            .map_err(|e| format!("Cannot write {}: {e}.", path.display()))?;
        eprintln!("The private key is in {}. The public key, to give to the other side:", path.display());
    }
    println!("alien:{}", hex(PublicKey::from(&private_key()?).as_bytes()));
    Ok(0)
}

// ---- the encrypted tunnel --------------------------------------------------

/// Where a datagram came from, and so where an answer goes.
#[derive(Clone, Copy, PartialEq)]
struct Route {
    path: usize,
    address: SocketAddr,
    hop: Option<Hop>, // it came past the kernel, and can go back so
}

/// A WireGuard tunnel to one peer, and where that peer last spoke from on each
/// path.
struct Tunnel {
    tunn: Tunn,
    secret: StaticSecret,
    peer: PublicKey,
    index: u32,
    label: String,
    routes: [Option<Route>; PATHS],
    heard: [u64; PATHS],
    quiet: [bool; PATHS],
    since: u64, // when the connection began
    probed: u64,
    reply: Option<(Vec<u8>, u64, usize)>, // the last handshake answer, when, and on which path
}

struct Path {
    udp: UdpSocket,
    xdp: Option<Xdp>,
    loss: u64, // percent of packets dropped on purpose, for tests
}

struct Socket {
    paths: Vec<Path>,
    turn: usize,
    seed: u64,
    out: Vec<u8>,
}

impl Socket {
    fn new(sockets: Vec<(UdpSocket, Option<Xdp>)>) -> io::Result<Socket> {
        // One number for every path, or one for each: 100,0.
        let loss = std::env::var("AGENT_BRIDGE_ALIEN_TEST_LOSS").unwrap_or_default();
        let loss: Vec<u64> = loss.split(',').map(|part| part.parse().unwrap_or(0)).collect();
        let mut paths = Vec::new();
        for (index, (udp, xdp)) in sockets.into_iter().enumerate() {
            udp.set_nonblocking(true)?;
            paths.push(Path { udp, xdp, loss: *loss.get(index).unwrap_or(&loss[0]) });
        }
        Ok(Socket { paths, turn: 0, seed: sys::random_u64() | 1, out: vec![0; 2048] })
    }

    fn descriptors(&self) -> impl Iterator<Item = RawFd> + '_ {
        let all = |path: &Path| {
            let past = path.xdp.iter().flat_map(Xdp::descriptors);
            std::iter::once(path.udp.as_raw_fd()).chain(past).collect::<Vec<_>>()
        };
        self.paths.iter().flat_map(all)
    }

    fn watch(&self, poll: &Poll) -> io::Result<()> {
        self.descriptors().try_for_each(|fd| poll.add(fd, SOCKET))
    }

    /// An interface that has gone leaves an error on its sockets.
    fn settle(&self, ready: &[(u64, u32)]) {
        if ready.iter().any(|(token, events)| *token == SOCKET && events & sys::ERROR != 0) {
            self.descriptors().for_each(sys::clear_error);
        }
    }

    /// The next datagram of any path, each path in its turn.
    fn take(&mut self, buffer: &mut [u8]) -> Option<(usize, Route)> {
        for _ in 0..self.paths.len() {
            self.turn = (self.turn + 1) % self.paths.len();
            let path = &mut self.paths[self.turn];
            if let Some((length, address, hop)) = path.xdp.as_mut().and_then(|xdp| xdp.take(buffer)) {
                return Some((length, Route { path: self.turn, address, hop: Some(hop) }));
            }
            if let Ok((length, address)) = path.udp.recv_from(buffer) {
                return Some((length, Route { path: self.turn, address, hop: None }));
            }
        }
        None
    }

    fn put(&mut self, length: usize, to: &Route) {
        let path = &mut self.paths[to.path];
        if path.loss > 0 {
            self.seed ^= self.seed << 13;
            self.seed ^= self.seed >> 7;
            self.seed ^= self.seed << 17;
            if self.seed % 100 < path.loss {
                return;
            }
        }
        if let (Some(xdp), Some(hop)) = (&mut path.xdp, &to.hop) {
            if xdp.put(&self.out[..length], to.address, hop) {
                return;
            }
        }
        // A packet that cannot be sent is a lost packet; it is asked for again.
        let _ = path.udp.send_to(&self.out[..length], to.address);
    }
}

impl Tunnel {
    fn new(secret: StaticSecret, peer: PublicKey, index: u32, label: String) -> Tunnel {
        let tunn = Tunn::new(secret.clone(), peer, None, Some(10), index, None);
        Tunnel {
            tunn,
            secret,
            peer,
            index,
            label,
            routes: [None; PATHS],
            heard: [0; PATHS],
            quiet: [false; PATHS],
            since: 0,
            probed: 0,
            reply: None,
        }
    }

    fn renew(&mut self) {
        self.tunn = Tunn::new(self.secret.clone(), self.peer, None, Some(10), self.index, None);
    }

    /// A connection begins: how the paths were before it says nothing.
    fn begin(&mut self) {
        self.since = sys::now_ns();
        for heard in &mut self.heard {
            if self.since.saturating_sub(*heard) > HOP_NS {
                *heard = 0;
            }
        }
        self.quiet = [false; PATHS];
    }

    /// An authentic packet came this way, so this is where the peer is now.
    fn learn(&mut self, from: Route) {
        self.routes[from.path] = Some(from);
        self.heard[from.path] = sys::now_ns();
    }

    /// Sends what was sealed into `socket.out` on every known path.
    fn put(&self, socket: &mut Socket, length: usize) {
        if length > 0 {
            let now = sys::now_ns();
            for route in self.routes.iter().flatten() {
                socket.put(length, &self.way(route, now));
            }
        }
    }

    /// A route that has been silent goes through the kernel, which finds the next
    /// hop anew if it has changed.
    fn way(&self, route: &Route, now: u64) -> Route {
        let fresh = now.saturating_sub(self.heard[route.path]) < HOP_NS;
        Route { hop: route.hop.filter(|_| fresh), ..*route }
    }

    /// Seals one packet of ours into `socket.out`. Without a session this makes the
    /// handshake instead, and the packet follows it.
    fn seal(&mut self, socket: &mut Socket, packet: &[u8]) -> usize {
        let total = IP_HEAD + packet.len();
        let mut inner = [0u8; IP_HEAD + PACKET_HEAD + PAYLOAD];
        inner[0] = 0x45;
        inner[2..4].copy_from_slice(&(total as u16).to_be_bytes());
        inner[8] = 64;
        inner[9] = 253; // an experimental protocol number
        inner[12..20].copy_from_slice(&[10, 0, 0, 1, 10, 0, 0, 2]);
        inner[IP_HEAD..total].copy_from_slice(packet);
        match self.tunn.encapsulate(&inner[..total], &mut socket.out) {
            TunnResult::WriteToNetwork(data) => data.len(),
            _ => 0,
        }
    }

    fn send(&mut self, socket: &mut Socket, packet: &[u8]) {
        let length = self.seal(socket, packet);
        self.put(socket, length);
    }

    /// Opens a datagram. Gives back our packet if there was one in it.
    fn receive(&mut self, socket: &mut Socket, datagram: &[u8], from: Route) -> Option<Vec<u8>> {
        const HANDSHAKE: u8 = 1; // WireGuard's type of a first message
        let mut input = datagram;
        loop {
            match self.tunn.decapsulate(Some(from.address.ip()), input, &mut socket.out) {
                TunnResult::WriteToNetwork(data) => {
                    let length = data.len();
                    if datagram.first() == Some(&HANDSHAKE) {
                        self.reply = Some((data.to_vec(), sys::now_ns(), from.path));
                    }
                    // An answer goes where the question came from, and on the other
                    // path too if that one is known.
                    socket.put(length, &from);
                    let now = sys::now_ns();
                    for route in self.routes.iter().flatten().filter(|route| route.path != from.path) {
                        socket.put(length, &self.way(route, now));
                    }
                    input = &[];
                }
                TunnResult::WriteToTunnelV4(data, _) => {
                    let got = data.get(IP_HEAD..).map(<[u8]>::to_vec);
                    self.learn(from);
                    return got;
                }
                // A handshake alone teaches no address: a hub that has restarted would
                // take an old one that somebody recorded.
                TunnResult::Done => return None,
                _ => {
                    // The second copy of a question that was answered on the other
                    // path. That path may be dead on the way back: answer here too.
                    if datagram.first() == Some(&HANDSHAKE) {
                        if let Some((data, at, _)) = self.reply.take_if(|(_, _, path)| *path != from.path) {
                            if sys::now_ns() - at < 1_000_000_000 {
                                socket.out[..data.len()].copy_from_slice(&data);
                                socket.put(data.len(), &from);
                            }
                        }
                    }
                    return None;
                }
            }
        }
    }

    fn tick(&mut self, socket: &mut Socket) {
        let (length, expired) = match self.tunn.update_timers(&mut socket.out) {
            TunnResult::WriteToNetwork(data) => (data.len(), false),
            TunnResult::Err(_) => (0, true),
            _ => (0, false),
        };
        self.put(socket, length);
        if expired {
            self.renew();
        }
    }

    /// With two paths: a packet on each alone. A copy that comes second is refused
    /// unread, so without this the slower path would teach its receiver nothing.
    fn probe(&mut self, socket: &mut Socket, now: u64) {
        if socket.paths.len() < 2 || now - self.probed < PROBE_NS {
            return;
        }
        self.probed = now;
        for route in self.routes.into_iter().flatten() {
            let length = self.seal(socket, &packet(PATH, 0, 0, 0, 0, &[]));
            if length > 0 {
                socket.put(length, &self.way(&route, now));
            }
        }
        if self.heard.iter().all(|heard| now.saturating_sub(*heard) > PATH_SILENCE_NS) {
            return; // not one path: the link's own silence deals with that
        }
        for path in 0..socket.paths.len() {
            let heard = self.heard[path];
            let quiet = now.saturating_sub(heard.max(self.since)) > PATH_SILENCE_NS;
            if quiet != self.quiet[path] {
                self.quiet[path] = quiet;
                let what = match (quiet, heard) {
                    (true, 0) => "has carried nothing yet. The other path carries on.",
                    (true, _) => "is silent. The other path carries on.",
                    _ => "is back.",
                };
                eprintln!("Path {} to {} {what}", path + 1, self.label);
            }
        }
    }
}

// ---- delivery --------------------------------------------------------------

#[derive(Default)]
struct Sending {
    next: u64, // the number of the last packet made
    unacked: VecDeque<(u64, Vec<u8>, u64)>, // number, packet, when sent
}

#[derive(Default)]
struct Receiving {
    next: u64, // the number expected
    early: BTreeMap<u64, (u8, Vec<u8>)>,
    partial: Vec<u8>,
    ready: VecDeque<Vec<u8>>, // records waiting for room in the ring
    highest: u64,             // the highest the sender says it has sent
}

/// One connection between two pumps.
struct Link {
    end: End,
    id: u64, // the instance of the side on the other machine
    sending: [Sending; 2],
    receiving: [Receiving; 2],
    heard: u64,
    told: u64, // when the last status went
    unacknowledged: u32,
    ack_due: Option<u64>,
    beat_seen: u64,
    record: Vec<u8>,
}

fn packet(kind: u8, lane: u8, flags: u8, link: u64, number: u64, payload: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(PACKET_HEAD + payload.len());
    out.extend_from_slice(&[kind, lane, flags, 0]);
    out.extend_from_slice(&link.to_le_bytes());
    out.extend_from_slice(&number.to_le_bytes());
    out.extend_from_slice(payload);
    out
}

struct Parsed<'a> {
    kind: u8,
    lane: usize,
    flags: u8,
    link: u64,
    number: u64,
    payload: &'a [u8],
}

fn parse(data: &[u8]) -> Option<Parsed<'_>> {
    let mut reader = Bytes(data);
    let (kind, lane, flags, _) = (reader.u8()?, reader.u8()?, reader.u8()?, reader.u8()?);
    let (link, number) = (reader.u64()?, reader.u64()?);
    Some(Parsed { kind, lane: usize::from(lane & 1), flags, link, number, payload: reader.0 })
}

impl Link {
    fn new(end: End, id: u64) -> Link {
        let now = sys::now_ns();
        let receiving = || Receiving { next: 1, ..Receiving::default() };
        Link {
            end,
            id,
            sending: Default::default(),
            receiving: [receiving(), receiving()],
            heard: now,
            told: 0,
            unacknowledged: 0,
            ack_due: None,
            beat_seen: 0,
            record: Vec::new(),
        }
    }

    /// Takes records off the ring while there is room on the way.
    fn pump_out(&mut self, tunnel: &mut Tunnel, socket: &mut Socket) -> Result<bool, Fault> {
        let mut worked = false;
        for lane in 0..2 {
            while (self.sending[lane].unacked.len() as u64) < WINDOW {
                let got = if lane == 0 {
                    self.end.receive(&mut self.record)?
                } else {
                    self.end.receive_cargo(&mut self.record)?
                };
                if !got {
                    break;
                }
                worked = true;
                let count = self.record.len().div_ceil(PAYLOAD).max(1);
                for index in 0..count {
                    let part = &self.record[index * PAYLOAD..self.record.len().min((index + 1) * PAYLOAD)];
                    let flags = u8::from(index == 0) * FIRST + u8::from(index + 1 == count) * LAST;
                    let sending = &mut self.sending[lane];
                    sending.next += 1;
                    let data = packet(DATA, lane as u8, flags, self.id, sending.next, part);
                    tunnel.send(socket, &data);
                    sending.unacked.push_back((sending.next, data, sys::now_ns()));
                }
            }
        }
        Ok(worked)
    }

    /// Puts what has arrived, in order, into the ring.
    fn pump_in(&mut self) -> Result<bool, Fault> {
        let mut worked = false;
        let limits = [MAX_FRAME, MAX_CARGO_RECORD];
        for lane in 0..2 {
            loop {
                let receiving = &mut self.receiving[lane];
                while let Some(record) = receiving.ready.front() {
                    let sent = if lane == 0 {
                        self.end.out.push(record, b"")
                    } else {
                        self.end.out_cargo.push(record, b"")
                    };
                    match sent {
                        Ok(bell) => {
                            receiving.ready.pop_front();
                            worked = true;
                            if bell {
                                self.end.ring_other();
                            }
                        }
                        Err(Fault::Full) => break,
                        Err(Fault::Broken) => return Err(Fault::Broken),
                    }
                }
                // The next packet is taken only when the ring takes records.
                if !receiving.ready.is_empty() {
                    break;
                }
                let Some((flags, part)) = receiving.early.remove(&receiving.next) else { break };
                receiving.next += 1;
                if flags & FIRST != 0 {
                    receiving.partial.clear();
                }
                receiving.partial.extend_from_slice(&part);
                if receiving.partial.len() > limits[lane] {
                    return Err(Fault::Broken);
                }
                if flags & LAST != 0 {
                    receiving.ready.push_back(std::mem::take(&mut receiving.partial));
                }
            }
        }
        Ok(worked)
    }

    fn data(&mut self, parsed: &Parsed) {
        let receiving = &mut self.receiving[parsed.lane];
        receiving.highest = receiving.highest.max(parsed.number.min(receiving.next + 2 * WINDOW));
        if parsed.number >= receiving.next && parsed.number < receiving.next + 2 * WINDOW {
            receiving.early.entry(parsed.number).or_insert_with(|| (parsed.flags, parsed.payload.to_vec()));
        }
        self.unacknowledged += 1;
        self.ack_due.get_or_insert(sys::now_ns() + 1_000_000);
    }

    /// What I have, what I miss, what I have sent, and that I am alive.
    fn status(&mut self, tunnel: &mut Tunnel, socket: &mut Socket, now: u64) {
        let mut body = Vec::with_capacity(128);
        body.extend_from_slice(&self.end.input.beat().to_le_bytes());
        body.extend_from_slice(&self.end.input.state().to_le_bytes());
        for lane in 0..2 {
            let receiving = &self.receiving[lane];
            body.extend_from_slice(&receiving.next.to_le_bytes());
            body.extend_from_slice(&self.sending[lane].next.to_le_bytes());
            let missing: Vec<u64> = (receiving.next..=receiving.highest)
                .filter(|number| !receiving.early.contains_key(number))
                .take(40)
                .collect();
            body.push(missing.len() as u8);
            for number in missing {
                body.extend_from_slice(&number.to_le_bytes());
            }
        }
        tunnel.send(socket, &packet(STATUS, 0, 0, self.id, 0, &body));
        self.told = now;
        self.unacknowledged = 0;
        self.ack_due = None;
    }

    fn peer_status(&mut self, tunnel: &mut Tunnel, socket: &mut Socket, body: &[u8]) {
        let mut reader = Bytes(body);
        let (Some(beat), Some(state)) = (reader.u64(), reader.u32()) else { return };
        if beat != self.beat_seen {
            self.beat_seen = beat;
            self.end.out.beat();
        }
        self.end.out.set_state(state);
        let now = sys::now_ns();
        for lane in 0..2 {
            let (Some(next), Some(sent), Some(count)) = (reader.u64(), reader.u64(), reader.u8()) else { return };
            let sending = &mut self.sending[lane];
            while sending.unacked.front().is_some_and(|(number, ..)| *number < next) {
                sending.unacked.pop_front();
            }
            let receiving = &mut self.receiving[lane];
            receiving.highest = receiving.highest.max(sent.min(receiving.next + 2 * WINDOW));
            for _ in 0..count {
                let Some(wanted) = reader.u64() else { return };
                if let Some(entry) = sending.unacked.iter_mut().find(|(number, ..)| *number == wanted) {
                    // Not again while the last copy may still be on its way.
                    if now - entry.2 > 2_000_000 {
                        entry.2 = now;
                        tunnel.send(socket, &entry.1);
                    }
                }
            }
        }
    }

    fn unsettled(&self) -> bool {
        self.sending.iter().any(|s| !s.unacked.is_empty()) || self.receiving.iter().any(|r| r.next <= r.highest)
    }

    /// When the next status is due.
    fn status_at(&self) -> u64 {
        let every = if self.unsettled() { 10_000_000 } else { 500_000_000 };
        let at = self.told + every;
        self.ack_due.map_or(at, |due| at.min(due))
    }

    fn tick(&mut self, tunnel: &mut Tunnel, socket: &mut Socket, now: u64) {
        if self.unacknowledged >= ACK_AFTER || now >= self.status_at() {
            self.status(tunnel, socket, now);
        }
    }

    fn bye(&self, tunnel: &mut Tunnel, socket: &mut Socket, reason: u32) {
        let data = packet(BYE, 0, 0, self.id, 0, &reason.to_le_bytes());
        for _ in 0..3 {
            tunnel.send(socket, &data);
        }
    }
}

/// Sleeps until a datagram, a ring or `timeout`.
fn rest(poll: &mut Poll, links: &[&Link], timeout: u64, ready: &mut Vec<(u64, u32)>) {
    let quiet = links.iter().fold(true, |quiet, link| link.end.sleep() && quiet);
    ready.clear();
    if quiet {
        poll.wait(timeout, ready);
    }
    for link in links {
        link.end.awake();
    }
}

const SOCKET: u64 = 1;
const WAKE: u64 = 2;

// ---- the hub's end ---------------------------------------------------------

static STOPPING: AtomicBool = AtomicBool::new(false);
static THREAD: Mutex<Option<std::thread::JoinHandle<()>>> = Mutex::new(None);

struct Remote {
    name: Name,
    tunnel: Tunnel,
    link: Option<Link>,
    instance: u64,      // of the process that holds the link
    replaced: Vec<u64>, // processes that another one with this key took over from
}

/// The way past the kernel for a socket, if an interface was named for it.
fn past_kernel(udp: &UdpSocket, interface: Option<&String>) -> Result<Option<Xdp>, String> {
    let Some(name) = interface else { return Ok(None) };
    let SocketAddr::V4(mut ours) = udp.local_addr().map_err(|e| e.to_string())? else {
        return Err("--xdp needs an IPv4 address.".into());
    };
    if ours.ip().is_unspecified() {
        ours.set_ip(xdp::address_of(name)?);
    } else if !xdp::holds(name, *ours.ip()) {
        return Err(format!("--xdp {name}: that interface does not have the address {}.", ours.ip()));
    }
    Xdp::open(name, ours).map(Some)
}

/// The network thread of a hub. The first `--xdp` is for the first `--udp`, and so on.
pub fn serve(addresses: &[String], interfaces: &[String], keys: Vec<(Name, [u8; 32])>, door: Door) -> Result<(), String> {
    let secret = private_key()?;
    let public = PublicKey::from(&secret);
    let mut sockets = Vec::new();
    let mut theirs = String::new();
    for (path, address) in addresses.iter().enumerate() {
        let udp = UdpSocket::bind(address).map_err(|e| format!("Cannot listen on {address}: {e}."))?;
        let local = udp.local_addr().map_err(|e| e.to_string())?;
        eprintln!("Listening for other machines on udp {local}.");
        theirs += &match local.ip().is_unspecified() {
            true => format!("--udp <this machine>:{} ", local.port()),
            false => format!("--udp {local} "),
        };
        let xdp = past_kernel(&udp, interfaces.get(path))?;
        sockets.push((udp, xdp));
    }
    eprintln!("Their side: {theirs}--hub-key alien:{}", hex(public.as_bytes()));
    let mut socket = Socket::new(sockets).map_err(|e| e.to_string())?;
    // Before the thread that reads what strangers send.
    sys::drop_capabilities().map_err(|e| format!("Cannot lay down this program's rights: {e}."))?;
    let mut remotes: Vec<Remote> = keys
        .into_iter()
        .enumerate()
        .map(|(index, (name, key))| Remote {
            name,
            tunnel: Tunnel::new(secret.clone(), PublicKey::from(key), index as u32 + 1, name.to_string()),
            link: None,
            instance: 0,
            replaced: Vec::new(),
        })
        .collect();
    let mut poll = Poll::new().map_err(|e| e.to_string())?;
    socket.watch(&poll).map_err(|e| e.to_string())?;

    let thread = std::thread::spawn(move || {
        let mut buffer = vec![0u8; 2048];
        let mut ready = Vec::new();
        let (mut last_work, mut ticked, mut leaving) = (0u64, 0u64, None::<u64>);
        loop {
            let mut worked = false;
            while let Some((length, from)) = socket.take(&mut buffer) {
                worked = true;
                let datagram = &buffer[..length];
                let which = match Tunn::parse_incoming_packet(datagram) {
                    Ok(Packet::HandshakeInit(init)) => parse_handshake_anon(&secret, &public, &init)
                        .ok()
                        .and_then(|half| {
                            remotes.iter().position(|r| *r.tunnel.peer.as_bytes() == half.peer_static_public)
                        }),
                    Ok(Packet::HandshakeResponse(p)) => Some((p.receiver_idx >> 8) as usize).and_then(|i| i.checked_sub(1)),
                    Ok(Packet::PacketCookieReply(p)) => Some((p.receiver_idx >> 8) as usize).and_then(|i| i.checked_sub(1)),
                    Ok(Packet::PacketData(p)) => Some((p.receiver_idx >> 8) as usize).and_then(|i| i.checked_sub(1)),
                    Err(_) => None,
                };
                let Some(remote) = which.and_then(|index| remotes.get_mut(index)) else { continue };
                let Some(data) = remote.tunnel.receive(&mut socket, datagram, from) else { continue };
                let Some(parsed) = parse(&data) else { continue };
                if parsed.kind == PATH {
                    continue; // where it came from is all it says
                }
                if parsed.kind == HELLO {
                    greet(remote, &mut socket, &door, &poll, &parsed);
                    continue;
                }
                let Some(link) = remote.link.as_mut().filter(|link| link.id == parsed.link) else {
                    // Of a connection this hub no longer has.
                    if parsed.kind != BYE {
                        let data = packet(BYE, 0, 0, parsed.link, 0, &CLOSED_STOPPING.to_le_bytes());
                        remote.tunnel.send(&mut socket, &data);
                    }
                    continue;
                };
                link.heard = sys::now_ns();
                match parsed.kind {
                    DATA => link.data(&parsed),
                    STATUS => link.peer_status(&mut remote.tunnel, &mut socket, parsed.payload),
                    BYE => drop_link(&poll, &mut remote.link),
                    _ => {}
                }
            }

            let now = sys::now_ns();
            for remote in &mut remotes {
                let Some(link) = remote.link.as_mut() else { continue };
                // Read first: what was written before the ring was closed still goes.
                let closed = link.end.input.closed();
                let gone = closed != 0 || link.end.hung_up();
                let moved = link.pump_out(&mut remote.tunnel, &mut socket).and_then(|a| Ok(a | link.pump_in()?));
                match moved {
                    Ok(moved) => worked |= moved,
                    Err(_) => {
                        link.bye(&mut remote.tunnel, &mut socket, CLOSED_BROKEN);
                        drop_link(&poll, &mut remote.link);
                        continue;
                    }
                }
                link.tick(&mut remote.tunnel, &mut socket, now);
                remote.tunnel.probe(&mut socket, now);
                let silent = now.saturating_sub(link.heard) > SILENCE_NS;
                if silent || (gone && !link.end.input.waiting() && !link.unsettled()) || (gone && closed == CLOSED_SLOW)
                {
                    let reason = if closed != 0 { closed } else { CLOSED_SLOW };
                    link.bye(&mut remote.tunnel, &mut socket, reason);
                    drop_link(&poll, &mut remote.link);
                }
            }
            if now - ticked > 100_000_000 {
                ticked = now;
                for remote in &mut remotes {
                    remote.tunnel.tick(&mut socket);
                }
            }

            // Asked to stop: what is on its way gets a moment to arrive.
            if STOPPING.load(Ordering::SeqCst) {
                let since = *leaving.get_or_insert(now);
                let done = remotes.iter().flat_map(|r| &r.link).all(|l| !l.end.input.waiting() && !l.unsettled());
                if done || now - since > 1_000_000_000 {
                    for remote in &mut remotes {
                        if let Some(link) = &remote.link {
                            link.bye(&mut remote.tunnel, &mut socket, CLOSED_STOPPING);
                        }
                    }
                    break;
                }
            }

            if worked {
                last_work = now;
            }
            if worked || now.saturating_sub(last_work) < SPIN_NS {
                std::hint::spin_loop();
                continue;
            }
            let links: Vec<&Link> = remotes.iter().flat_map(|r| &r.link).collect();
            let next = links.iter().map(|l| l.status_at()).min().unwrap_or(u64::MAX);
            let timeout = next.saturating_sub(now).clamp(100_000, 50_000_000);
            rest(&mut poll, &links, timeout, &mut ready);
            socket.settle(&ready);
            for link in links {
                sys::silence_bell(&link.end.bell);
            }
        }
    });
    if let Ok(mut slot) = THREAD.lock() {
        *slot = Some(thread);
    }
    Ok(())
}

/// After the sequencer stopped: lets the last lines reach the other machines.
pub fn drain() {
    STOPPING.store(true, Ordering::SeqCst);
    if let Some(thread) = THREAD.lock().ok().and_then(|mut slot| slot.take()) {
        let _ = thread.join();
    }
}

fn drop_link(poll: &Poll, link: &mut Option<Link>) {
    if let Some(link) = link.take() {
        poll.remove(link.end.bell.as_raw_fd());
        poll.remove(link.end.stream.as_raw_fd());
    }
}

/// A side on another machine asks to join. Only a packet of a live session gets
/// here, so a replayed one throws nobody out.
fn greet(remote: &mut Remote, socket: &mut Socket, door: &Door, poll: &Poll, parsed: &Parsed) {
    let welcome = packet(WELCOME_PACKET, 0, 0, parsed.link, 0, &[]);
    if remote.link.as_ref().is_some_and(|link| link.id == parsed.link) {
        return remote.tunnel.send(socket, &welcome); // asked twice
    }
    let mut reader = Bytes(parsed.payload);
    let (Some(cargo), Some(version), Some(instance)) = (reader.u8(), reader.short(), reader.u64()) else { return };
    if version != VERSION {
        eprintln!("{} uses another version of the format. Run the same revision on every side.", remote.name);
        return;
    }
    // The older of two processes with one key is told to stop, or each would
    // throw the other out for ever.
    if remote.replaced.contains(&instance) {
        let bye = packet(BYE, 0, 0, parsed.link, 0, &CLOSED_REPLACED.to_le_bytes());
        return remote.tunnel.send(socket, &bye);
    }
    if remote.link.is_some() && remote.instance != instance {
        eprintln!("{} joined from another process. The older one is told to stop.", remote.name);
        if remote.replaced.len() >= 16 {
            remote.replaced.remove(0);
        }
        remote.replaced.push(remote.instance);
    }
    remote.instance = instance;
    drop_link(poll, &mut remote.link);
    let Ok((mine, theirs)) = UnixStream::pair() else { return };
    let join = Join { name: remote.name.to_string(), instance: parsed.link, cargo: cargo != 0 };
    door.adopt(Adopted { stream: theirs, join, mark: MARK_KEY });
    let _ = mine.set_read_timeout(Some(std::time::Duration::from_secs(1)));
    let Ok(Ok((_, end))) = End::joined(&mine) else { return };
    let watched = poll.add(end.bell.as_raw_fd(), WAKE).and_then(|_| poll.add(end.stream.as_raw_fd(), WAKE));
    if watched.is_ok() {
        remote.link = Some(Link::new(end, parsed.link));
        remote.tunnel.begin();
        remote.tunnel.send(socket, &welcome);
    }
}

// ---- the other machine's end -----------------------------------------------

struct Ask {
    stream: UnixStream,
}

/// For a side whose hub is on another machine: the connector, which hands each
/// new connection to a network thread that plays the hub to it.
pub fn remote(addresses: &[String], interfaces: &[String], hub_key: [u8; 32]) -> Result<Connector, String> {
    let secret = private_key()?;
    let mut tunnel = Tunnel::new(secret, PublicKey::from(hub_key), 1, "the hub".into());
    let mut sockets = Vec::new();
    for (path, address) in addresses.iter().enumerate() {
        let target = address
            .to_socket_addrs()
            .ok()
            .and_then(|mut found| found.next())
            .ok_or_else(|| format!("Cannot resolve {address}. Use HOST:PORT."))?;
        let local: SocketAddr = match (interfaces.get(path), target.ip()) {
            (Some(name), IpAddr::V4(_)) => SocketAddrV4::new(xdp::address_of(name)?, 0).into(),
            (Some(_), _) => return Err("--xdp needs an IPv4 address.".into()),
            (None, IpAddr::V4(_)) => ([0, 0, 0, 0], 0).into(),
            (None, IpAddr::V6(_)) => ([0u16; 8], 0).into(),
        };
        let udp = UdpSocket::bind(local).map_err(|e| e.to_string())?;
        let xdp = past_kernel(&udp, interfaces.get(path))?;
        sockets.push((udp, xdp));
        tunnel.routes[path] = Some(Route { path, address: target, hop: None });
    }
    let socket = Socket::new(sockets).map_err(|e| e.to_string())?;
    sys::drop_capabilities().map_err(|e| format!("Cannot lay down this program's rights: {e}."))?;
    let (send, receive) = std::sync::mpsc::channel::<Ask>();
    let wake = Arc::new(sys::eventfd().map_err(|e| e.to_string())?);
    {
        let wake = wake.clone();
        let poll = Poll::new().map_err(|e| e.to_string())?;
        socket.watch(&poll).map_err(|e| e.to_string())?;
        poll.add(wake.as_raw_fd(), WAKE).map_err(|e| e.to_string())?;
        let thread = std::thread::spawn(move || dial(tunnel, socket, poll, receive, &wake));
        if let Ok(mut slot) = THREAD.lock() {
            *slot = Some(thread);
        }
    }
    Ok(connector(send, wake))
}

fn connector(send: Sender<Ask>, wake: Arc<OwnedFd>) -> Connector {
    Box::new(move |join: &Join| {
        let (mine, theirs) = UnixStream::pair()?;
        // The pump needs no token: the key is what proves this side.
        (&mine).write_all(join.request("-").as_bytes())?;
        send.send(Ask { stream: theirs }).map_err(|_| io::Error::from(io::ErrorKind::BrokenPipe))?;
        sys::ring_bell(&wake);
        Ok(mine)
    })
}

fn dial(mut tunnel: Tunnel, mut socket: Socket, mut poll: Poll, asks: Receiver<Ask>, wake: &OwnedFd) {
    let mut buffer = vec![0u8; 2048];
    let mut ready = Vec::new();
    let mut greeting: Option<(UnixStream, u64, Vec<u8>, u64)> = None; // stream, link id, hello, last sent
    let mut link: Option<Link> = None;
    let (mut last_work, mut ticked) = (0u64, 0u64);
    let mut leaving = None::<u64>;
    loop {
        let mut worked = false;
        match asks.try_recv() {
            Ok(ask) => {
                drop_link(&poll, &mut link);
                let mut text = [0u8; 300];
                let length = io::Read::read(&mut &ask.stream, &mut text).unwrap_or(0);
                let text = String::from_utf8_lossy(&text[..length]).into_owned();
                if let Ok((join, _)) = Join::parse(&text) {
                    // A new number for each connection, so that nothing of an
                    // older one is taken for part of it.
                    let id = sys::random_u64();
                    let mut payload = vec![join.cargo as u8];
                    put_short(&mut payload, VERSION);
                    payload.extend_from_slice(&join.instance.to_le_bytes());
                    greeting = Some((ask.stream, id, packet(HELLO, 0, 0, id, 0, &payload), 0));
                }
            }
            // The side is gone: what it wrote goes out, then a goodbye.
            Err(std::sync::mpsc::TryRecvError::Disconnected) => {
                leaving.get_or_insert(sys::now_ns());
            }
            Err(std::sync::mpsc::TryRecvError::Empty) => {}
        }
        while let Some((length, from)) = socket.take(&mut buffer) {
            worked = true;
            let Some(data) = tunnel.receive(&mut socket, &buffer[..length], from) else { continue };
            let Some(parsed) = parse(&data) else { continue };
            if parsed.kind == WELCOME_PACKET {
                if greeting.as_ref().is_some_and(|(_, id, ..)| *id == parsed.link) {
                    let Some((stream, id, ..)) = greeting.take() else { continue };
                    // The slot here is a placeholder: the welcome says the real one.
                    let Ok(end) = End::accept(stream, 0) else { continue };
                    let watched =
                        poll.add(end.bell.as_raw_fd(), WAKE).and_then(|_| poll.add(end.stream.as_raw_fd(), WAKE));
                    if watched.is_ok() {
                        link = Some(Link::new(end, id));
                        tunnel.begin();
                    }
                }
                continue;
            }
            if parsed.kind == BYE && Bytes(parsed.payload).u32() == Some(CLOSED_REPLACED) {
                if greeting.as_ref().is_some_and(|(_, id, ..)| *id == parsed.link) {
                    if let Some((mut stream, ..)) = greeting.take() {
                        let _ = stream.write_all(b"no\nAnother process took this name. This side stops.\n");
                    }
                    continue;
                }
            }
            let Some(current) = link.as_mut().filter(|link| link.id == parsed.link) else { continue };
            current.heard = sys::now_ns();
            match parsed.kind {
                DATA => current.data(&parsed),
                STATUS => current.peer_status(&mut tunnel, &mut socket, parsed.payload),
                BYE => {
                    // Whatever already arrived is delivered before the end.
                    let _ = current.pump_in();
                    let reason = Bytes(parsed.payload).u32().unwrap_or(CLOSED_STOPPING);
                    current.end.out.close(reason);
                    drop_link(&poll, &mut link);
                }
                _ => {}
            }
        }

        let now = sys::now_ns();
        if let Some((_, _, hello, sent)) = greeting.as_mut() {
            if now - *sent > 200_000_000 {
                *sent = now;
                tunnel.send(&mut socket, hello);
            }
        }
        if let Some(current) = link.as_mut() {
            let gone = current.end.hung_up();
            let moved = current.pump_out(&mut tunnel, &mut socket).and_then(|a| Ok(a | current.pump_in()?));
            let failed = match moved {
                Ok(moved) => {
                    worked |= moved;
                    false
                }
                Err(_) => true,
            };
            current.tick(&mut tunnel, &mut socket, now);
            let silent = now.saturating_sub(current.heard) > SILENCE_NS;
            if failed || silent || (gone && !current.end.input.waiting() && !current.unsettled()) {
                current.bye(&mut tunnel, &mut socket, CLOSED_STOPPING);
                drop_link(&poll, &mut link);
            }
        }
        if let Some(since) = leaving {
            if link.is_none() || now - since > 1_000_000_000 {
                if let Some(current) = &link {
                    current.bye(&mut tunnel, &mut socket, CLOSED_STOPPING);
                }
                return;
            }
        }
        if link.is_some() || greeting.is_some() {
            tunnel.probe(&mut socket, now);
        }
        if now - ticked > 100_000_000 {
            ticked = now;
            tunnel.tick(&mut socket);
        }

        if worked {
            last_work = now;
        }
        if worked || now.saturating_sub(last_work) < SPIN_NS {
            std::hint::spin_loop();
            continue;
        }
        let links: Vec<&Link> = link.iter().collect();
        let next = links.first().map_or(now + 50_000_000, |l| l.status_at());
        rest(&mut poll, &links, next.saturating_sub(now).clamp(100_000, 50_000_000), &mut ready);
        socket.settle(&ready);
        sys::silence_bell(wake);
        for link in links {
            sys::silence_bell(&link.end.bell);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fuzz::Chance;

    /// Packets reach these only from a listed key, and even so nothing in one
    /// may end the program.
    #[test]
    fn no_packet_from_a_listed_key_ends_the_hub() {
        let (mine, theirs) = UnixStream::pair().unwrap();
        let end = End::accept(theirs, 1).unwrap();
        let (_, mut far) = End::joined(&mine).unwrap().unwrap();
        let mut link = Link::new(end, 5);
        let mut socket = Socket::new(vec![(UdpSocket::bind("127.0.0.1:0").unwrap(), None)]).unwrap();
        let mut tunnel = Tunnel::new(StaticSecret::from([1; 32]), PublicKey::from([2; 32]), 1, "x".into());

        let number = |n: u64| n.to_le_bytes().to_vec();
        let mut status = [number(1), vec![0, 0, 0, 0]].concat();
        for _ in 0..2 {
            status.extend([number(1), number(3), vec![2], number(1), number(2)].concat());
        }
        let templates = vec![
            packet(DATA, 0, FIRST | LAST, 5, 1, b"record"),
            packet(DATA, 1, FIRST, 5, 2, b"piece"),
            packet(DATA, 0, 0, 5, u64::MAX, b"x"),
            packet(STATUS, 0, 0, 5, 0, &status),
        ];
        let mut chance = Chance(0x2027);
        let mut taken = Vec::new();
        for _ in 0..50_000 {
            let mut data = chance.damaged(&templates);
            // Mostly near what is expected, so that records are put together.
            if data.len() >= PACKET_HEAD && chance.below(2) == 0 {
                let near = link.receiving[usize::from(data[1] & 1)].next + chance.below(4) as u64;
                data[12..20].copy_from_slice(&near.to_le_bytes());
            }
            let Some(parsed) = parse(&data) else { continue };
            match parsed.kind {
                DATA => link.data(&parsed),
                STATUS => link.peer_status(&mut tunnel, &mut socket, parsed.payload),
                _ => {}
            }
            if link.pump_in().is_err() {
                link.receiving = [Receiving { next: 1, ..Receiving::default() }, Receiving { next: 1, ..Receiving::default() }];
            }
            while matches!(far.receive(&mut taken), Ok(true)) {}
            while matches!(far.receive_cargo(&mut taken), Ok(true)) {}
        }
    }
}
