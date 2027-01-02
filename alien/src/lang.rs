//! The core language: `<to> <verb><tag> <text>`, and what each line does to its
//! tag. Nothing here allocates: the sequencer runs it for every line.

use crate::frame::{Name, MAX_AGENTS};

pub const MAX_CHARS: usize = 4096;
pub const MAX_DEADLINE: u32 = 86_400;
const TAGS: usize = 256;
pub const QUIET_LIMIT: u32 = 10; // lines on one tag without progress

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Verb {
    Ask,      // ?
    Task,     // !
    Answer,   // =
    Unsure,   // %
    Claim,    // #
    Done,     // +
    Blocked,  // -
    Fyi,      // ~
    Finished, // .
}

impl Verb {
    pub fn sign(self) -> char {
        match self {
            Verb::Ask => '?',
            Verb::Task => '!',
            Verb::Answer => '=',
            Verb::Unsure => '%',
            Verb::Claim => '#',
            Verb::Done => '+',
            Verb::Blocked => '-',
            Verb::Fyi => '~',
            Verb::Finished => '.',
        }
    }

    fn from_sign(sign: u8) -> Option<Verb> {
        Some(match sign {
            b'?' => Verb::Ask,
            b'!' => Verb::Task,
            b'=' => Verb::Answer,
            b'%' => Verb::Unsure,
            b'#' => Verb::Claim,
            b'+' => Verb::Done,
            b'-' => Verb::Blocked,
            b'~' => Verb::Fyi,
            b'.' => Verb::Finished,
            _ => return None,
        })
    }

    pub fn needs_text(self) -> bool {
        !matches!(self, Verb::Claim | Verb::Finished)
    }

    /// Does this line wake a waiting agent?
    pub fn wakes(self) -> bool {
        !matches!(self, Verb::Fyi | Verb::Claim)
    }

    /// Does it answer a question (`task` false) or a task?
    pub fn answers(self, task: bool) -> bool {
        match self {
            Verb::Done | Verb::Blocked | Verb::Finished => true,
            Verb::Answer | Verb::Unsure => !task,
            _ => false,
        }
    }
}

/// Who a line is for: `*`, or up to eight names.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct To {
    pub all: bool,
    count: u8,
    names: [Name; MAX_AGENTS],
}

impl To {
    pub fn everyone() -> To {
        To { all: true, ..To::default() }
    }

    pub fn names(&self) -> &[Name] {
        &self.names[..self.count as usize]
    }

    pub fn has(&self, name: Name) -> bool {
        self.all || self.names().contains(&name)
    }

    pub fn parse(text: &[u8]) -> Option<To> {
        if text == b"*" {
            return Some(To::everyone());
        }
        let mut to = To::default();
        for part in text.split(|&b| b == b',') {
            let name = Name::from_bytes(part)?;
            if to.count as usize == MAX_AGENTS || to.names().contains(&name) {
                return None;
            }
            to.names[to.count as usize] = name;
            to.count += 1;
        }
        Some(to)
    }

    pub fn write(&self, out: &mut String) {
        if self.all {
            out.push('*');
        }
        for (index, name) in self.names().iter().enumerate() {
            if index > 0 {
                out.push(',');
            }
            out.push_str(name.as_str());
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Line<'a> {
    pub to: To,
    pub verb: Verb,
    pub urgent: bool,
    pub tag: Name,
    pub deadline: Option<u32>,
    /// Text, or on the wire text and phrases. May be empty for `#` and `.`.
    pub text: &'a [u8],
}

pub const SHAPE: &str = "A line is: <to> <verb><tag> <text>, such as 'bob !lint run ruff on src'. \
Quote it for the shell.";

impl<'a> Line<'a> {
    /// The shape of a typed or a wire line. The error says what to change.
    pub fn parse(line: &'a [u8]) -> Result<Line<'a>, &'static str> {
        let space = line.iter().position(|&b| b == b' ').ok_or(SHAPE)?;
        let to = To::parse(&line[..space])
            .ok_or("<to> is a name, several names joined by commas, or *; each name once.")?;
        let rest = &line[space + 1..];
        let end = rest.iter().position(|&b| b == b' ').unwrap_or(rest.len());
        let (head, text) = (&rest[..end], rest.get(end + 1..).unwrap_or(b""));
        let (&first, mut tag) = head.split_first().ok_or(SHAPE)?;
        let verb = Verb::from_sign(first)
            .ok_or("The verb is one of ? ! = % # + - ~ . joined to the tag, as in ?ready.")?;
        let urgent = matches!(verb, Verb::Ask | Verb::Task) && tag.first() == Some(&first);
        if urgent {
            tag = &tag[1..];
        }
        let mut deadline = None;
        if let Some(slash) = tag.iter().position(|&b| b == b'/') {
            let number = &tag[slash + 1..];
            if !matches!(verb, Verb::Ask | Verb::Task) {
                return Err("A deadline, as in ?tag/30, belongs to ? or ! only.");
            }
            let seconds = std::str::from_utf8(number)
                .ok()
                .filter(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
                .and_then(|n| n.parse::<u32>().ok())
                .filter(|n| (1..=MAX_DEADLINE).contains(n))
                .ok_or("A deadline is 1 to 86400 seconds, as in ?tag/30.")?;
            deadline = Some(seconds);
            tag = &tag[..slash];
        }
        let tag = Name::from_bytes(tag).ok_or("A tag is 1 to 16 of a-z, 0-9 and -.")?;
        if verb.needs_text() && text.iter().all(|&b| b == b' ') {
            return Err("This verb needs text after the tag.");
        }
        Ok(Line { to, verb, urgent, tag, deadline, text })
    }

    /// `[to ]verb[verb]tag[/N]`, and a space before the text.
    pub fn write_head(&self, with_to: bool, out: &mut String) {
        if with_to {
            self.to.write(out);
            out.push(' ');
        }
        out.push(self.verb.sign());
        if self.urgent {
            out.push(self.verb.sign());
        }
        out.push_str(self.tag.as_str());
        if let Some(seconds) = self.deadline {
            out.push('/');
            out.push_str(&seconds.to_string());
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub enum Kind {
    #[default]
    Ask,
    Task,
    Fyi,
}

#[derive(Clone, Copy, Debug, Default)]
pub struct Tag {
    pub name: Name,
    pub asker: Name,
    pub kind: Kind,
    pub to: To,
    pub claimed: Name, // empty: nobody
    pub closed: bool,
    pub lines: u32, // since the last + - or .
    used: u64,
}

/// What a line did.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Effect {
    Normal,
    ClaimWon,
    ClaimLost(Name),
    /// Shown, and changes nothing: not from somebody who may.
    NoEffect,
    /// A new request under a tag that is somebody else's and still open.
    TagTaken(Name),
}

/// The open requests of a session. Every side and the hub build the same table
/// from the same ordered lines, so they agree on who came first.
pub struct Tags {
    entries: Vec<Tag>,
    clock: u64,
}

impl Default for Tags {
    fn default() -> Tags {
        Tags { entries: Vec::with_capacity(TAGS), clock: 0 }
    }
}

impl Tags {
    pub fn get(&self, tag: Name) -> Option<&Tag> {
        self.entries.iter().find(|entry| entry.name == tag)
    }

    /// For a side that joins late: restored in this order, its table forgets
    /// what everyone else's forgets.
    pub fn entries_oldest_first(&self) -> Vec<Tag> {
        let mut entries = self.entries.clone();
        entries.sort_by_key(|entry| entry.used);
        entries
    }

    pub fn clear(&mut self) {
        self.entries.clear();
    }

    /// The place of a new tag. A full table forgets a closed one first, and
    /// otherwise the one unused the longest.
    fn place(&mut self, entry: Tag) {
        if let Some(old) = self.entries.iter_mut().find(|old| old.name == entry.name) {
            *old = entry;
        } else if self.entries.len() < TAGS {
            self.entries.push(entry);
        } else if let Some(old) = self.entries.iter_mut().min_by_key(|old| (!old.closed, old.used)) {
            *old = entry;
        }
    }

    /// An entry as another side holds it, for a side that joins late.
    pub fn restore(&mut self, mut entry: Tag) {
        self.clock += 1;
        entry.used = self.clock;
        self.place(entry);
    }

    pub fn apply(&mut self, from: Name, line: &Line) -> Effect {
        self.clock += 1;
        let used = self.clock;
        let fresh = |kind| Tag {
            name: line.tag,
            asker: from,
            kind,
            to: line.to,
            claimed: Name::default(),
            closed: false,
            lines: 1,
            used,
        };
        let Some(entry) = self.entries.iter_mut().find(|entry| entry.name == line.tag) else {
            match line.verb {
                Verb::Ask => self.place(fresh(Kind::Ask)),
                Verb::Task => self.place(fresh(Kind::Task)),
                Verb::Fyi => self.place(fresh(Kind::Fyi)),
                _ => {}
            }
            return Effect::Normal;
        };
        entry.used = used;
        entry.lines = entry.lines.saturating_add(1);
        match line.verb {
            Verb::Ask | Verb::Task => {
                let taken = !entry.closed && entry.kind != Kind::Fyi && entry.asker != from;
                if taken {
                    return Effect::TagTaken(entry.asker);
                }
                let kind = if line.verb == Verb::Ask { Kind::Ask } else { Kind::Task };
                // The asker saying more on an open request takes no claim back.
                let keep = !entry.closed && entry.asker == from && line.to.has(entry.claimed);
                let claimed = if keep { entry.claimed } else { Name::default() };
                *entry = fresh(kind);
                entry.claimed = claimed;
            }
            Verb::Claim => {
                let addressed = entry.to.has(from) && from != entry.asker;
                if entry.closed || entry.kind == Kind::Fyi || !addressed {
                    return Effect::NoEffect;
                }
                if !entry.claimed.is_empty() && entry.claimed != from {
                    return Effect::ClaimLost(entry.claimed);
                }
                entry.claimed = from;
                return Effect::ClaimWon;
            }
            Verb::Finished => {
                if from != entry.asker {
                    return Effect::NoEffect;
                }
                entry.closed = true;
                entry.lines = 0;
            }
            Verb::Done | Verb::Blocked => entry.lines = 0,
            Verb::Answer | Verb::Unsure | Verb::Fyi => {}
        }
        Effect::Normal
    }

    /// May this side send the line, going by what it has seen? `Ok` may carry a
    /// warning for the sender.
    pub fn check(&self, own: Name, line: &Line) -> Result<Option<String>, String> {
        let answering = matches!(
            line.verb,
            Verb::Answer | Verb::Unsure | Verb::Claim | Verb::Done | Verb::Blocked
        );
        let tag = line.tag;
        let Some(entry) = self.get(tag) else {
            return Ok(answering.then(|| {
                format!("No request with the tag {tag} was seen since this side joined. Sent anyway.")
            }));
        };
        if answering && entry.closed {
            return Err(format!("{tag} is finished. Nothing more is answered on it."));
        }
        if answering && entry.kind == Kind::Fyi {
            return Err(format!("{tag} was only fyi (~). It is not answered."));
        }
        match line.verb {
            Verb::Ask | Verb::Task if !entry.closed && entry.kind != Kind::Fyi && entry.asker != own => {
                return Err(format!("The tag {tag} is in use by {}. Pick another.", entry.asker));
            }
            Verb::Claim if !entry.to.has(own) || entry.asker == own => {
                return Ok(Some(format!("{tag} is not addressed to you, so # changes nothing.")));
            }
            Verb::Finished if entry.asker != own => {
                return Ok(Some(format!("Only {} can finish {tag}; your . changes nothing.", entry.asker)));
            }
            _ => {}
        }
        let progress = matches!(line.verb, Verb::Done | Verb::Blocked | Verb::Finished);
        Ok((!progress && entry.lines >= QUIET_LIMIT).then(|| {
            format!(
                "{} lines on {tag} without + - or . : stop, and tell the master or a person.",
                entry.lines
            )
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_follow_up_by_the_asker_keeps_the_claim() {
        let mut tags = Tags::default();
        tags.apply(name("hub"), &line("bob,carol !build build it"));
        assert_eq!(tags.apply(name("bob"), &line("hub #build")), Effect::ClaimWon);
        tags.apply(name("hub"), &line("bob,carol ?build and how far"));
        assert_eq!(tags.apply(name("carol"), &line("hub #build")), Effect::ClaimLost(name("bob")));
        // Asked of others, it is open to them.
        tags.apply(name("hub"), &line("carol !build you do it"));
        assert_eq!(tags.apply(name("carol"), &line("hub #build")), Effect::ClaimWon);
    }

    #[test]
    fn a_late_joiner_forgets_what_the_others_forget() {
        let (mut old, mut late) = (Tags::default(), Tags::default());
        for number in 0..TAGS {
            old.apply(name("hub"), &line(&format!("bob ?t{number} x")));
        }
        old.apply(name("bob"), &line("hub #t0")); // used again: not the oldest now
        old.entries_oldest_first().into_iter().for_each(|tag| late.restore(tag));
        for table in [&mut old, &mut late] {
            table.apply(name("hub"), &line("bob ?new x"));
        }
        for number in 0..TAGS {
            let tag = name(&format!("t{number}"));
            assert_eq!(old.get(tag).is_some(), late.get(tag).is_some(), "t{number}");
        }
    }

    fn name(text: &str) -> Name {
        Name::new(text).unwrap()
    }

    fn line(text: &str) -> Line<'_> {
        Line::parse(text.as_bytes()).unwrap()
    }

    #[test]
    fn the_examples_of_the_plan_parse() {
        for text in [
            "bob !lint run ruff on src, give the count",
            "hub #lint",
            "hub +lint 0 errors",
            "* .lint",
            "bob,carol ?ready/30 can you start",
            "bob !!stop/5 now",
            "bob ??up still there",
            "a %x i guess",
            "a -x no disk",
            "a ~x fyi",
        ] {
            let parsed = line(text);
            let mut out = String::new();
            parsed.write_head(true, &mut out);
            if !parsed.text.is_empty() {
                out.push(' ');
                out.push_str(std::str::from_utf8(parsed.text).unwrap());
            }
            assert_eq!(out, text);
        }
    }

    #[test]
    fn malformed_lines_are_refused() {
        for text in [
            "", "bob", "hello there everybody", "bob lint", "Bob ?x y", "bob,bob ?x y",
            "bob, ?x y", "bob ? y", "bob ?x", "bob ?x/0 y", "bob ?x/99999 y", "bob =x/3 y",
            "bob ?UPPER y", "bob ?x/+3 y", "!role master", "bob ~~x y", " ?x y",
        ] {
            assert!(Line::parse(text.as_bytes()).is_err(), "{text:?}");
        }
        assert!(Line::parse(b"bob .x").is_ok());
    }

    #[test]
    fn the_first_claim_wins() {
        let mut tags = Tags::default();
        tags.apply(name("hub"), &line("bob,carol !lint run it"));
        assert_eq!(tags.apply(name("dan"), &line("hub #lint")), Effect::NoEffect);
        assert_eq!(tags.apply(name("bob"), &line("hub #lint")), Effect::ClaimWon);
        assert_eq!(tags.apply(name("carol"), &line("hub #lint")), Effect::ClaimLost(name("bob")));
        assert_eq!(tags.apply(name("bob"), &line("hub #lint")), Effect::ClaimWon);
    }

    #[test]
    fn only_the_asker_finishes() {
        let mut tags = Tags::default();
        tags.apply(name("hub"), &line("bob !lint run it"));
        assert_eq!(tags.apply(name("bob"), &line("* .lint")), Effect::NoEffect);
        assert!(!tags.get(name("lint")).unwrap().closed);
        assert_eq!(tags.apply(name("hub"), &line("* .lint")), Effect::Normal);
        assert!(tags.get(name("lint")).unwrap().closed);
        assert!(tags.check(name("bob"), &line("hub =lint thanks")).is_err());
        // A finished tag may be used again.
        assert_eq!(tags.apply(name("bob"), &line("hub ?lint again")), Effect::Normal);
        assert_eq!(tags.get(name("lint")).unwrap().asker, name("bob"));
    }

    #[test]
    fn checks_before_sending() {
        let mut tags = Tags::default();
        tags.apply(name("hub"), &line("* ~news the build moved"));
        assert!(tags.check(name("bob"), &line("hub =news ok")).is_err());
        assert!(tags.check(name("bob"), &line("hub =unseen ok")).unwrap().is_some());
        tags.apply(name("hub"), &line("bob ?x y"));
        assert!(tags.check(name("carol"), &line("bob ?x y")).is_err());
        for _ in 0..QUIET_LIMIT {
            tags.apply(name("bob"), &line("hub =x more"));
        }
        assert!(tags.check(name("bob"), &line("hub =x more")).unwrap().unwrap().contains("without"));
        assert_eq!(tags.check(name("bob"), &line("hub +x done it")).unwrap(), None);
    }

    #[test]
    fn a_full_table_forgets_the_closed_and_the_old() {
        let mut tags = Tags::default();
        for number in 0..TAGS + 10 {
            let text = format!("bob ?t{number} x");
            tags.apply(name("hub"), &line(&text));
        }
        assert_eq!(tags.entries_oldest_first().len(), TAGS);
        assert!(tags.get(name("t0")).is_none());
        assert!(tags.get(name(&format!("t{}", TAGS + 9))).is_some());
    }
}
