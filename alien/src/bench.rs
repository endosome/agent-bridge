//! `alien bench`: the wire clock on this machine, through the sequencer. Two
//! bare ends, so that only the transport is measured.

use crate::dialect::Books;
use crate::frame::*;
use crate::hub::{Adopted, Door, Hub};
use crate::link::{End, Join};
use crate::recorder::Histogram;
use crate::sys::{self, Poll};
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;

fn join(door: &Door, name: &str) -> Result<End, String> {
    let (mine, theirs) = UnixStream::pair().map_err(|e| e.to_string())?;
    let join = Join { name: name.into(), instance: sys::random_u64(), cargo: true };
    door.adopt(Adopted { stream: theirs, join, mark: MARK_USER });
    match End::joined(&mine) {
        Ok(Ok((_, end))) => Ok(end),
        _ => Err("The sequencer refused the benchmark.".into()),
    }
}

/// Waits until a line arrives: spinning, or asleep on the bell.
fn next_line(end: &mut End, poll: Option<&mut Poll>, frame: &mut Vec<u8>) -> Option<Head> {
    let mut ready = Vec::new();
    let mut poll = poll;
    let until = sys::now_ns() + 2_000_000_000;
    loop {
        while let Ok(true) = end.receive(frame) {
            if let Some((head, _)) = Head::decode(frame) {
                if head.kind == LINE {
                    return Some(head);
                }
            }
        }
        if sys::now_ns() > until {
            return None;
        }
        match poll.as_deref_mut() {
            Some(poll) => {
                if end.sleep() {
                    poll.wait(100_000_000, &mut ready);
                }
                end.awake();
                sys::silence_bell(&end.bell);
            }
            None => std::hint::spin_loop(),
        }
    }
}

/// The time of each of `rounds` lines, sent one at a time. With `batch` above
/// one, that many are sent back to back, and the time is the batch's, from its
/// first line sent to its last received, divided among them.
fn measure(asleep: bool, spin: bool, rounds: u32, gap_ns: u64, batch: u32) -> Result<Histogram, String> {
    let mut hub =
        Hub::new(None, String::new(), Books::default(), crate::hub::writer(None)).map_err(|e| e.to_string())?;
    hub.spin = spin;
    let door = hub.door();
    let (stop, bell) = hub.stopper();
    let sequencer = std::thread::spawn(move || hub.run());
    let mut writer = join(&door, "writer")?;
    let mut reader = join(&door, "reader")?;

    let (done, next) = std::sync::mpsc::sync_channel::<()>(1);
    let receiving = std::thread::spawn(move || {
        let mut poll = Poll::new().ok()?;
        poll.add(reader.bell.as_raw_fd(), 1).ok()?;
        let mut histogram = Histogram::default();
        let mut frame = Vec::new();
        let _ = done.send(());
        for _ in 0..rounds {
            let mut first = 0;
            for index in 0..batch {
                let head = next_line(&mut reader, asleep.then_some(&mut poll), &mut frame)?;
                if index == 0 {
                    first = head.sent;
                }
            }
            histogram.add(sys::now_ns().saturating_sub(first) / batch as u64);
            let _ = done.send(());
        }
        Some(histogram)
    });
    let mut frame = Vec::new();
    let body = b"reader ~bench one line of ordinary length, sixty bytes or so";
    next.recv().map_err(|e| e.to_string())?;
    for round in 0..rounds {
        if gap_ns > 0 {
            // Long enough for every spinner to go to sleep.
            std::thread::sleep(std::time::Duration::from_nanos(gap_ns));
        }
        for index in 0..batch {
            let head = Head { kind: LINE, own: round * batch + index + 1, sent: sys::now_ns(), ..Head::default() };
            writer.send(&head, body).map_err(|_| "The ring filled up.")?;
        }
        next.recv().map_err(|_| "A line did not arrive.")?;
        while let Ok(true) = writer.receive(&mut frame) {}
    }
    let histogram = receiving.join().ok().flatten().ok_or("A line did not arrive.")?;
    stop.store(true, std::sync::atomic::Ordering::SeqCst);
    sys::ring_bell(&bell);
    let _ = sequencer.join();
    Ok(histogram)
}

pub fn run(_args: &[String]) -> Result<i32, String> {
    let cases = [
        ("reader asleep, through the sequencer", true, false, 2000, 1_000_000, 1),
        ("reader asleep, sequencer never sleeping", true, true, 2000, 1_000_000, 1),
        ("a line at a time, everyone spinning", false, false, 100_000, 0, 1),
        ("in bursts of 64, a line", false, false, 4000, 0, 64),
    ];
    for (label, asleep, spin, rounds, gap_ns, batch) in cases {
        println!("{}", measure(asleep, spin, rounds, gap_ns, batch)?.report(label));
    }
    Ok(0)
}
