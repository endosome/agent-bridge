//! The role rules of `agent_bridge/core.py` in group form, written a second time.
//! `tests/role_runs.json` is played against both: order and timing count.

use std::collections::VecDeque;

pub const ANNOUNCE: &str = "!role ";
pub const ACK: &str = " ack";
pub const NO_ROLE: &str = "none";
pub const ACKS_PER_MINUTE: usize = 5; // warnings
pub const GROUP_ACKS_PER_MINUTE: usize = 10;
pub const GATHER_NS: u64 = 1_000_000_000;
const SECOND: u64 = 1_000_000_000;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Role {
    Master,
    Worker,
}

impl Role {
    pub fn parse(text: &str) -> Option<Role> {
        match text {
            "master" => Some(Role::Master),
            "worker" => Some(Role::Worker),
            _ => None,
        }
    }

    pub fn word(self) -> &'static str {
        match self {
            Role::Master => "master",
            Role::Worker => "worker",
        }
    }
}

/// At most `count` events in any minute.
pub struct RateLimit {
    pub count: usize,
    times: VecDeque<u64>,
}

impl RateLimit {
    pub fn new(count: usize) -> RateLimit {
        RateLimit { count, times: VecDeque::new() }
    }

    /// Nanoseconds until another event fits.
    pub fn delay(&mut self, now: u64) -> u64 {
        let window = 60 * SECOND;
        while self.times.front().is_some_and(|&t| now.saturating_sub(t) >= window) {
            self.times.pop_front();
        }
        match self.times.front() {
            Some(&first) if self.times.len() >= self.count => window - now.saturating_sub(first),
            _ => 0,
        }
    }

    pub fn allow(&mut self, now: u64) -> bool {
        if self.delay(now) > 0 {
            return false;
        }
        self.record(now);
        true
    }

    /// Count an event that is happening whether it fits or not.
    pub fn record(&mut self, now: u64) {
        self.times.push_back(now);
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Label {
    Directive,
    Suggestion,
    Unconfirmed,
    Peer,
}

impl Label {
    pub fn text(self) -> &'static str {
        match self {
            Label::Directive => "DIRECTIVE",
            Label::Suggestion => "suggestion",
            Label::Unconfirmed => "peer role unconfirmed",
            Label::Peer => "peer",
        }
    }
}

/// What an announcement asks of this side.
#[derive(Default, Debug, PartialEq)]
pub struct Absorbed {
    pub answer: bool,
    /// Another agent also calls itself master.
    pub two_masters: bool,
}

/// The local role, and whatever role the named master has announced.
pub struct Session {
    pub role: Option<Role>,
    pub master: Option<String>,
    pub peer: Option<Role>,
    warnings: RateLimit,
}

impl Session {
    pub fn new(role: Option<Role>, master: Option<String>) -> Session {
        Session { role, master, peer: None, warnings: RateLimit::new(ACKS_PER_MINUTE) }
    }

    pub fn announcement(&self, ack: bool) -> String {
        let word = self.role.map_or(NO_ROLE, Role::word);
        format!("{ANNOUNCE}{word}{}", if ack { ACK } else { "" })
    }

    /// None if the text is not one of the exact frames: then it changes nothing.
    pub fn absorb(&mut self, sender: &str, text: &str, now: u64) -> Option<Absorbed> {
        let word = text.strip_prefix(ANNOUNCE)?;
        let answered = word.ends_with(ACK);
        let word = word.strip_suffix(ACK).unwrap_or(word);
        let mut claimed = Role::parse(word);
        if claimed.is_none() && word != NO_ROLE {
            return None;
        }
        let mut out = Absorbed::default();
        if claimed == Some(Role::Master) && self.role == Some(Role::Master) {
            out.two_masters = self.warnings.allow(now);
            claimed = None;
        }
        if self.master.as_deref() == Some(sender) {
            self.peer = claimed;
        }
        // Only a master's role matters to the others, so only it answers.
        out.answer = self.role == Some(Role::Master) && !answered;
        Some(out)
    }

    /// A connection was replaced; with None, every one.
    pub fn forget(&mut self, sender: Option<&str>) {
        if sender.is_none() || sender == self.master.as_deref() {
            self.peer = None;
        }
    }

    pub fn label(&self, sender: &str) -> Label {
        match self.role {
            None => Label::Peer,
            Some(Role::Master) => Label::Suggestion,
            Some(Role::Worker) if self.master.as_deref() != Some(sender) => Label::Suggestion,
            Some(Role::Worker) if self.peer == Some(Role::Master) => Label::Directive,
            Some(Role::Worker) => Label::Unconfirmed,
        }
    }
}

/// When role frames go out: an announcement at once, answers gathered for a
/// second and at most ten a minute.
pub struct RoleClock {
    announce: bool,
    answer_at: Option<u64>,
    pub acks: RateLimit,
}

impl Default for RoleClock {
    fn default() -> RoleClock {
        RoleClock { announce: false, answer_at: None, acks: RateLimit::new(GROUP_ACKS_PER_MINUTE) }
    }
}

impl RoleClock {
    pub fn announce(&mut self) {
        self.announce = true;
    }

    pub fn answer(&mut self, now: u64) {
        self.answer_at.get_or_insert(now + GATHER_NS);
    }

    /// When something is next to be sent.
    pub fn due(&mut self, now: u64) -> Option<u64> {
        if self.announce {
            Some(now)
        } else {
            let at = self.answer_at?;
            Some(at.max(now + self.acks.delay(now)))
        }
    }

    /// What to send now: true for an announcement, which also does the work of
    /// an answer; false for an answer.
    pub fn take(&mut self, now: u64) -> Option<bool> {
        if self.due(now)? > now {
            return None;
        }
        let fresh = std::mem::take(&mut self.announce);
        self.answer_at = None;
        if !fresh {
            self.acks.record(now);
        }
        Some(fresh)
    }

    /// The connection is gone; a new one announces again.
    pub fn stop(&mut self) {
        self.announce = false;
        self.answer_at = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    /// Runs recorded from the Python rules by `tests/alien_runs.py`.
    #[test]
    fn the_recorded_runs_of_the_python_rules() {
        let runs: Value = serde_json::from_str(include_str!("../tests/role_runs.json")).unwrap();
        let runs = runs.as_array().unwrap();
        assert!(runs.len() >= 100, "the recording is short");
        for (number, run) in runs.iter().enumerate() {
            let mut session = Session::new(
                run["role"].as_str().and_then(Role::parse),
                run["master"].as_str().map(String::from),
            );
            let mut clock = RoleClock::default();
            let mut got = Vec::new();
            let at = |ms: u64| 1_000 * SECOND + ms * 1_000_000;
            // Sends everything that falls due up to `until`.
            let drain = |session: &Session, clock: &mut RoleClock, got: &mut Vec<Value>, now: &mut u64, until: u64| {
                while let Some(due) = clock.due(*now).filter(|&due| due <= until) {
                    *now = due.max(*now);
                    let Some(fresh) = clock.take(*now) else { break };
                    got.push(json!(["sent", (*now - at(0)) / 1_000_000, session.announcement(!fresh)]));
                }
                *now = until;
            };
            let mut now = at(0);
            for event in run["events"].as_array().unwrap() {
                let (kind, time) = (event[0].as_str().unwrap(), event[1].as_u64().unwrap());
                drain(&session, &mut clock, &mut got, &mut now, at(time));
                match kind {
                    "announce" => clock.announce(),
                    "role" => {
                        let (sender, text) = (event[2].as_str().unwrap(), event[3].as_str().unwrap());
                        match session.absorb(sender, text, now) {
                            Some(absorbed) => {
                                if absorbed.answer {
                                    clock.answer(now);
                                }
                            }
                            None => got.push(json!(["ignored", time])),
                        }
                    }
                    "reset" => {
                        session.forget(event[2].as_str());
                        if event[2].is_null() {
                            clock.announce();
                        }
                    }
                    "line" => {
                        let sender = event[2].as_str().unwrap();
                        got.push(json!(["label", time, session.label(sender).text()]));
                    }
                    other => panic!("unknown event {other}"),
                }
                drain(&session, &mut clock, &mut got, &mut now, at(time));
            }
            let end = now + 200 * SECOND;
            drain(&session, &mut clock, &mut got, &mut now, end);
            assert_eq!(Value::Array(got), run["outcome"], "run {number}: {run}");
        }
    }
}
