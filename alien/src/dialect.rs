//! Phrasebooks. A line on the wire is text in which the byte FF starts a
//! phrase: FF, book, phrase number, then the words for its holes. FF never
//! occurs in UTF-8, so nothing typed can forge a phrase.

use crate::frame::Name;
use std::collections::HashMap;

pub const PLAIN: u8 = 0;
pub const CODE: u8 = 1;
const OPS: u8 = 2;
pub const SLANG: u8 = 0xfe;
pub const MAX_PHRASES: usize = 256;
pub const MAX_SENTENCE: usize = 200; // characters
pub const MAX_BOOKS: usize = 16;
const MAX_HOLES: usize = 8;
pub const MARK: u8 = 0xff;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Hole {
    Number, // {n}
    Path,   // {p}
    Commit, // {c}
    Text,   // {t}, the last hole: it takes the rest
}

impl Hole {
    fn accepts(self, word: &str) -> bool {
        match self {
            Hole::Number => !word.is_empty() && word.len() <= 12 && word.bytes().all(|b| b.is_ascii_digit()),
            Hole::Path => !word.is_empty() && !word.contains(char::is_whitespace),
            Hole::Commit => (4..=40).contains(&word.len()) && word.bytes().all(|b| b.is_ascii_hexdigit()),
            Hole::Text => !word.trim().is_empty(),
        }
    }

    fn wants(self) -> &'static str {
        match self {
            Hole::Number => "a number",
            Hole::Path => "a path without spaces",
            Hole::Commit => "a commit, 4 to 40 hex digits",
            Hole::Text => "some text",
        }
    }
}

#[derive(Clone, Debug)]
pub struct Phrase {
    pub code: Name,
    pub sentence: String,
    pub holes: Vec<Hole>,
    pub coiner: Name, // empty unless slang
}

impl Phrase {
    pub fn new(code: &str, sentence: &str) -> Result<Phrase, String> {
        let code = Name::new(code).ok_or_else(|| format!("A code is 1 to 16 of a-z, 0-9 and -: {code:?}."))?;
        if sentence.trim().is_empty() || sentence.chars().count() > MAX_SENTENCE {
            return Err(format!("The sentence for :{code} must be 1 to {MAX_SENTENCE} characters."));
        }
        if sentence.chars().any(|c| c.is_control()) {
            return Err(format!("The sentence for :{code} holds a control character."));
        }
        let mut holes = Vec::new();
        let mut rest = sentence;
        while let Some(at) = rest.find('{') {
            let hole = match rest.get(at..at + 3) {
                Some("{n}") => Hole::Number,
                Some("{p}") => Hole::Path,
                Some("{c}") => Hole::Commit,
                Some("{t}") => Hole::Text,
                _ => {
                    rest = &rest[at + 1..];
                    continue;
                }
            };
            if holes.last() == Some(&Hole::Text) {
                return Err(format!(":{code}: {{t}} takes the rest of the line, so it must be the last hole."));
            }
            holes.push(hole);
            rest = &rest[at + 3..];
        }
        if holes.len() > MAX_HOLES {
            return Err(format!(":{code} has more than {MAX_HOLES} holes."));
        }
        Ok(Phrase { code, sentence: sentence.to_string(), holes, coiner: Name::default() })
    }

    fn fill(&self, args: &[&str]) -> String {
        let mut out = String::new();
        let mut rest = self.sentence.as_str();
        let mut args = args.iter();
        while let Some(at) = rest.find('{') {
            if matches!(rest.get(at..at + 3), Some("{n}" | "{p}" | "{c}" | "{t}")) {
                out.push_str(&rest[..at]);
                out.push_str(args.next().copied().unwrap_or(""));
                rest = &rest[at + 3..];
            } else {
                out.push_str(&rest[..at + 1]);
                rest = &rest[at + 1..];
            }
        }
        out.push_str(rest);
        out
    }
}

#[derive(Clone, Debug)]
pub struct Book {
    pub id: u8,
    pub name: String,
    pub parent: Option<u8>,
    pub phrases: Vec<Option<Phrase>>, // by number
}

impl Book {
    fn new(id: u8, name: &str, parent: Option<u8>) -> Book {
        Book { id, name: name.to_string(), parent, phrases: Vec::new() }
    }

    fn find(&self, code: Name) -> Option<u8> {
        self.phrases.iter().position(|p| p.as_ref().is_some_and(|p| p.code == code)).map(|n| n as u8)
    }

    pub fn set(&mut self, number: u8, phrase: Phrase) {
        if self.phrases.len() <= number as usize {
            self.phrases.resize(number as usize + 1, None);
        }
        self.phrases[number as usize] = Some(phrase);
    }
}

/// The built-in book for work on code.
const CODE_BOOK: &[(&str, &str)] = &[
    ("tp", "all {n} tests passed, none skipped"),
    ("tf", "{n} of {n} tests failed"),
    ("ts", "{n} tests passed, {n} skipped"),
    ("tr", "the tests in {p} pass"),
    ("nt", "I did not run the tests"),
    ("ci", "committed as {c}, not pushed"),
    ("cp", "committed and pushed as {c}"),
    ("nc", "nothing is committed"),
    ("br", "the work is on branch {p}"),
    ("df", "{n} files changed, {n} lines added, {n} removed"),
    ("rv", "please review commit {c}"),
    ("rok", "reviewed, no faults found"),
    ("rf", "reviewed, {n} faults found"),
    ("er", "error in {p} at line {n}: {t}"),
    ("fx", "fixed in {p} at line {n}"),
    ("lc", "lint is clean"),
    ("lf", "lint reports {n} problems"),
    ("bo", "the build succeeds"),
    ("bf", "the build fails: {t}"),
    ("nr", "I cannot read {p}"),
    ("mg", "merged commit {c}"),
    ("uc", "I have not checked this"),
];

/// The built-in book for machines and services. Who speaks it has the codes of
/// `code` too. A claim has a second phrase for when it was not checked: a phrase is
/// quickly written, and read as fact.
const OPS_BOOK: &[(&str, &str)] = &[
    ("dy", "{p} is deployed, and I checked that it works"),
    ("du", "{p} is deployed, but I have not checked that it works"),
    ("dn", "{p} is not deployed"),
    ("up", "{p} is up: I checked it just now"),
    ("dw", "{p} is down"),
    ("rs", "I restarted {p}, and it is up again"),
    ("rq", "{p} needs a restart; I have not done it"),
    ("rb", "I rolled {p} back to {t}"),
    ("cr", "{p} runs with its new configuration"),
    ("cu", "the configuration of {p} is changed but not loaded yet"),
    ("bk", "there is a backup of {p}, and restoring it was tested"),
    ("bu", "there is a backup of {p}, but restoring it was not tested"),
    ("nb", "there is no backup of {p}"),
    ("dk", "the disk of {p} is {n} percent full"),
    ("ms", "{p} answers in {n} ms"),
    ("hs", "{p} answers with HTTP status {n}"),
    ("lg", "the log of {p} says: {t}"),
    ("mt", "I am working on {p}: please leave it alone until I say so"),
    ("ap", "I need my own user's approval before I do this"),
    ("nx", "I changed nothing"),
];

#[derive(Clone, Debug)]
pub struct Books {
    list: Vec<Book>,
    slang: Book,
}

impl Default for Books {
    fn default() -> Books {
        let built_in = |id, name, parent, phrases: &[(&str, &str)]| {
            let mut book = Book::new(id, name, parent);
            for (number, (code, sentence)) in phrases.iter().enumerate() {
                book.set(number as u8, Phrase::new(code, sentence).expect("a built-in book"));
            }
            book
        };
        let code = built_in(CODE, "code", None, CODE_BOOK);
        let ops = built_in(OPS, "ops", Some(CODE), OPS_BOOK);
        Books { list: vec![Book::new(PLAIN, "plain", None), code, ops], slang: Book::new(SLANG, "slang", None) }
    }
}

/// How a reader wants phrases.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Read {
    Long,
    Short,
}

pub struct Expanded {
    pub text: String,
    pub used: Vec<(u8, u8)>,
    /// Longer than a reader takes; the rest was refused.
    pub cut: bool,
}

enum Piece<'a> {
    Text(&'a str),
    Phrase(u8, u8, &'a Phrase, [&'a str; MAX_HOLES]),
}

impl Books {
    /// A book with nothing but what every session has, to be filled from a welcome.
    pub fn empty() -> Books {
        Books { list: Vec::new(), slang: Book::new(SLANG, "slang", None) }
    }

    pub fn books(&self) -> impl Iterator<Item = &Book> {
        self.list.iter().chain(std::iter::once(&self.slang))
    }

    pub fn book(&self, id: u8) -> Option<&Book> {
        self.books().find(|book| book.id == id)
    }

    fn book_mut(&mut self, id: u8) -> Option<&mut Book> {
        if id == SLANG {
            return Some(&mut self.slang);
        }
        self.list.iter_mut().find(|book| book.id == id)
    }

    pub fn named(&self, name: &str) -> Option<u8> {
        self.list.iter().find(|book| book.name == name).map(|book| book.id)
    }

    pub fn add_book(&mut self, id: u8, name: &str, parent: Option<u8>) {
        if id != SLANG && self.book(id).is_none() && self.list.len() < MAX_BOOKS {
            self.list.push(Book::new(id, name, parent));
        }
    }

    pub fn set_phrase(&mut self, book: u8, number: u8, phrase: Phrase) {
        if let Some(book) = self.book_mut(book) {
            book.set(number, phrase);
        }
    }

    /// A dialect file: `code<TAB>sentence` lines, `#` comments, and first of all
    /// optionally `from <book>`.
    pub fn load(&mut self, name: &str, content: &str) -> Result<(), String> {
        let wrong = |line: usize, what: &str| format!("Dialect {name}, line {line}: {what}");
        if Name::new(name).is_none() {
            return Err(format!("A dialect's name, from its file, is 1 to 16 of a-z, 0-9 and -: {name:?}."));
        }
        if self.named(name).is_some() || name == "slang" {
            return Err(format!("There is already a dialect called {name}."));
        }
        if self.list.len() >= MAX_BOOKS {
            return Err(format!("At most {MAX_BOOKS} dialects."));
        }
        let id = self.list.iter().map(|book| book.id).max().unwrap_or(0) + 1;
        let mut book = Book::new(id, name, None);
        let mut first = true;
        for (index, line) in content.lines().enumerate() {
            let line = line.trim_end_matches('\r');
            if line.trim().is_empty() || line.starts_with('#') {
                continue;
            }
            if let Some(parent) = line.strip_prefix("from ").filter(|_| first) {
                let found = self.named(parent.trim());
                book.parent = Some(found.ok_or_else(|| wrong(index + 1, "load the parent dialect first."))?);
                first = false;
                continue;
            }
            first = false;
            let (code, sentence) =
                line.split_once('\t').ok_or_else(|| wrong(index + 1, "expected code<TAB>sentence."))?;
            let phrase = Phrase::new(code, sentence).map_err(|error| wrong(index + 1, &error))?;
            if book.find(phrase.code).is_some() {
                return Err(wrong(index + 1, "the code is given twice."));
            }
            if book.phrases.len() >= MAX_PHRASES {
                return Err(wrong(index + 1, "too many phrases."));
            }
            book.set(book.phrases.len() as u8, phrase);
        }
        self.list.push(book);
        Ok(())
    }

    /// Where `code` leads for a writer who speaks `book`: that book, then its
    /// parents, then the room's slang.
    pub fn lookup(&self, speak: u8, code: Name) -> Option<(u8, u8)> {
        let mut at = Some(speak);
        for _ in 0..MAX_BOOKS {
            let Some(book) = at.and_then(|id| self.book(id)) else { break };
            if let Some(number) = book.find(code) {
                return Some((book.id, number));
            }
            at = book.parent;
        }
        self.slang.find(code).map(|number| (SLANG, number))
    }

    /// Is the code taken by any book or by slang?
    pub fn taken(&self, code: Name) -> bool {
        self.books().any(|book| book.find(code).is_some())
    }

    /// Adds a coined phrase. The first of a code stands for the whole epoch.
    pub fn coin(&mut self, coiner: Name, code: &str, sentence: &str) -> Result<u8, String> {
        let mut phrase = Phrase::new(code, sentence)?;
        if self.taken(phrase.code) {
            return Err(format!(":{code} already has a meaning. A code keeps its first one."));
        }
        let number = self.slang.phrases.len();
        if number >= MAX_PHRASES {
            return Err(format!("There are {MAX_PHRASES} coined phrases already."));
        }
        phrase.coiner = coiner;
        self.slang.set(number as u8, phrase);
        Ok(number as u8)
    }

    fn phrase(&self, book: u8, number: u8) -> Option<&Phrase> {
        self.book(book)?.phrases.get(number as usize)?.as_ref()
    }

    /// The text a sender typed, as it goes on the wire. `defs` are the writer's
    /// private shorthand, expanded here and nowhere else.
    pub fn encode(&self, text: &str, speak: u8, defs: &HashMap<Name, String>) -> Result<Vec<u8>, String> {
        let mut out = Vec::with_capacity(text.len());
        let words: Vec<&str> = text.split(' ').collect();
        let is_code = |word: &str| word.len() > 1 && word.starts_with(':') && !word.starts_with("::");
        let unescape = |word: &str| -> String {
            if word.starts_with("::") {
                word[1..].to_string()
            } else {
                word.to_string()
            }
        };
        let (mut index, mut literal, mut phrases) = (0, Vec::<String>::new(), 0);
        while index < words.len() {
            let word = words[index];
            index += 1;
            if !is_code(word) {
                literal.push(unescape(word));
                continue;
            }
            let code = Name::new(&word[1..]);
            if let Some(value) = code.and_then(|code| defs.get(&code)) {
                literal.push(value.clone());
                continue;
            }
            let found = code.and_then(|code| self.lookup(speak, code));
            let Some((book, number)) = found else {
                return Err(format!("Unknown code {word}. Write {} for a colon.", "::"));
            };
            let phrase = self.phrase(book, number).ok_or("The book changed.")?;
            // Literal words go before the phrase; a space divides them from a
            // phrase before them.
            if !literal.is_empty() {
                if phrases > 0 {
                    out.push(b' ');
                }
                out.extend_from_slice(literal.join(" ").as_bytes());
                literal.clear();
            }
            out.extend_from_slice(&[MARK, book, number]);
            phrases += 1;
            let mut args: Vec<String> = Vec::new();
            for &hole in &phrase.holes {
                let value = if hole == Hole::Text {
                    let mut rest = Vec::new();
                    while index < words.len() && !is_code(words[index]) {
                        rest.push(unescape(words[index]));
                        index += 1;
                    }
                    rest.join(" ")
                } else {
                    let next = words.get(index).copied().unwrap_or("");
                    index += 1;
                    match next.strip_prefix(':').and_then(Name::new).and_then(|c| defs.get(&c)) {
                        Some(value) => value.clone(),
                        None => unescape(next),
                    }
                };
                if !hole.accepts(&value) {
                    return Err(format!(
                        "{word} is \"{}\": it wants {}, not {value:?}.",
                        phrase.sentence,
                        hole.wants()
                    ));
                }
                args.push(value);
            }
            out.extend_from_slice(args.join(" ").as_bytes());
        }
        if !literal.is_empty() {
            if phrases > 0 {
                out.push(b' ');
            }
            out.extend_from_slice(literal.join(" ").as_bytes());
        }
        Ok(out)
    }

    /// Gives each piece of wire text to `piece`, without allocating. None if
    /// the text breaks the FF rule.
    fn walk<'a>(&'a self, wire: &'a [u8], mut piece: impl FnMut(Piece<'a>)) -> Option<()> {
        // A book or phrase number may itself be FF, so walk the bytes.
        let mut at = wire.iter().position(|&b| b == MARK).unwrap_or(wire.len());
        let first = std::str::from_utf8(&wire[..at]).ok()?;
        if !first.is_empty() {
            piece(Piece::Text(first));
        }
        while at < wire.len() {
            let (&book, &number) = (wire.get(at + 1)?, wire.get(at + 2)?);
            let start = at + 3;
            let end = wire[start..].iter().position(|&b| b == MARK).map_or(wire.len(), |n| start + n);
            let mut rest = std::str::from_utf8(&wire[start..end]).ok()?;
            let phrase = self.phrase(book, number)?;
            let mut args = [""; MAX_HOLES];
            for (index, &hole) in phrase.holes.iter().enumerate() {
                let value = if hole == Hole::Text {
                    // The hole before a {t} leaves its space behind.
                    let all = std::mem::take(&mut rest);
                    if index > 0 {
                        all.strip_prefix(' ')?
                    } else {
                        all
                    }
                } else {
                    if index > 0 {
                        rest = rest.strip_prefix(' ')?;
                    }
                    let length = rest.find(' ').unwrap_or(rest.len());
                    let (value, left) = rest.split_at(length);
                    rest = left;
                    value
                };
                if !hole.accepts(value) {
                    return None;
                }
                args[index] = value;
            }
            piece(Piece::Phrase(book, number, phrase, args));
            if !rest.is_empty() {
                piece(Piece::Text(rest.strip_prefix(' ')?));
            }
            at = end;
        }
        Some(())
    }

    pub fn valid(&self, wire: &[u8]) -> bool {
        match std::str::from_utf8(wire) {
            Ok(_) => true,
            Err(_) => self.walk(wire, |_| {}).is_some(),
        }
    }

    /// Wire text as a reader sees it, at most `limit` characters. None if it
    /// breaks the FF rule.
    pub fn expand(&self, wire: &[u8], read: Read, limit: usize) -> Option<Expanded> {
        let mut pieces = Vec::new();
        self.walk(wire, |piece| pieces.push(piece))?;
        let mut text = String::new();
        let mut used = Vec::new();
        let mut after_phrase = false;
        for (index, piece) in pieces.iter().enumerate() {
            match piece {
                Piece::Text(literal) => {
                    if index > 0 {
                        text.push(' ');
                    }
                    if read == Read::Short {
                        // A literal colon must not look like a code.
                        for (position, word) in literal.split(' ').enumerate() {
                            if position > 0 {
                                text.push(' ');
                            }
                            if word.len() > 1 && word.starts_with(':') {
                                text.push(':');
                            }
                            text.push_str(word);
                        }
                    } else {
                        text.push_str(literal);
                    }
                    after_phrase = false;
                }
                Piece::Phrase(book, number, phrase, args) => {
                    used.push((*book, *number));
                    match read {
                        Read::Long => {
                            if after_phrase {
                                text.push_str("; ");
                            } else if index > 0 {
                                text.push(' ');
                            }
                            text.push_str(&phrase.fill(&args[..phrase.holes.len()]));
                        }
                        Read::Short => {
                            if index > 0 {
                                text.push(' ');
                            }
                            text.push(':');
                            text.push_str(phrase.code.as_str());
                            for arg in &args[..phrase.holes.len()] {
                                text.push(' ');
                                text.push_str(arg);
                            }
                        }
                    }
                    after_phrase = true;
                }
            }
            if text.len() > limit * 4 {
                break;
            }
        }
        let cut = match text.char_indices().nth(limit) {
            Some((at, _)) => {
                text.truncate(at);
                true
            }
            None => false,
        };
        Some(Expanded { text, used, cut })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn encode(books: &Books, text: &str) -> Vec<u8> {
        books.encode(text, CODE, &HashMap::new()).unwrap()
    }

    fn long(books: &Books, wire: &[u8]) -> String {
        books.expand(wire, Read::Long, 4096).unwrap().text
    }

    #[test]
    fn the_example_of_the_plan() {
        let books = Books::default();
        let wire = encode(&books, ":tp 41 :ci ab12cd");
        assert_eq!(wire, [&[0xff, 1, 0][..], b"41", &[0xff, 1, 5], b"ab12cd"].concat());
        assert_eq!(long(&books, &wire), "all 41 tests passed, none skipped; committed as ab12cd, not pushed");
        assert_eq!(books.expand(&wire, Read::Short, 4096).unwrap().text, ":tp 41 :ci ab12cd");
    }

    #[test]
    fn text_and_phrases_mix_both_ways() {
        let books = Books::default();
        for (typed, shown) in [
            ("nothing special here", "nothing special here"),
            ("ok: :lc and more", "ok: lint is clean and more"),
            ("see :tr src/x.py now", "see the tests in src/x.py pass now"),
            (":er src/x.py 12 bad  name :nc", "error in src/x.py at line 12: bad  name; nothing is committed"),
            ("::x is a colon, src/x.py:12 is not a code", ":x is a colon, src/x.py:12 is not a code"),
            (":ts 3 1", "3 tests passed, 1 skipped"),
        ] {
            let wire = encode(&books, typed);
            assert_eq!(long(&books, &wire), shown, "{typed}");
            // The short form, typed again, means the same.
            let short = books.expand(&wire, Read::Short, 4096).unwrap().text;
            assert_eq!(long(&books, &encode(&books, &short)), shown, "{short}");
        }
    }

    #[test]
    fn a_wrong_hole_or_code_is_refused_at_the_writer() {
        let books = Books::default();
        for bad in [":zz", ":tp", ":tp many", ":ci zzzz", ":er x y z", ":bf", ":) hi", ":TP 3"] {
            assert!(books.encode(bad, CODE, &HashMap::new()).is_err(), "{bad}");
        }
        assert!(books.encode(":tp 3", PLAIN, &HashMap::new()).is_err());
    }

    #[test]
    fn shorthand_is_expanded_by_the_writer() {
        let books = Books::default();
        let defs = HashMap::from([(Name::new("t1").unwrap(), "tests/test_tailcat.py".to_string())]);
        let wire = books.encode("run :t1 then :tr :t1", CODE, &defs).unwrap();
        assert_eq!(long(&books, &wire), "run tests/test_tailcat.py then the tests in tests/test_tailcat.py pass");
    }

    #[test]
    fn families_and_slang() {
        let mut books = Books::default();
        books.load("farm", "from code\n# machines\nup\t{p} is up\n").unwrap();
        let farm = books.named("farm").unwrap();
        let wire = books.encode(":up db1 :lc", farm, &HashMap::new()).unwrap();
        assert_eq!(long(&books, &wire), "db1 is up; lint is clean");
        assert!(books.encode(":up db1", CODE, &HashMap::new()).is_err());
        let bob = Name::new("bob").unwrap();
        books.coin(bob, "gg", "good to go with {n}").unwrap();
        assert!(books.coin(bob, "gg", "something else").is_err());
        assert!(books.coin(bob, "tp", "something else").is_err());
        assert!(books.coin(bob, "up", "something else").is_err());
        let wire = books.encode(":gg 4", PLAIN, &HashMap::new()).unwrap();
        assert_eq!(long(&books, &wire), "good to go with 4");
        assert!(books.load("bad", "x {t} {n}\t{t} then {n}\n").is_err());
        assert!(books.load("bad", "x\t{t} then {n}\n").is_err());
        assert!(books.load("bad", "nottab\n").is_err());
        assert!(books.load("ops", "y\tz\n").is_err());
    }

    #[test]
    fn a_reader_expands_no_further_than_its_limit() {
        let mut books = Books::default();
        let bob = Name::new("bob").unwrap();
        books.coin(bob, "big", &"x".repeat(200)).unwrap();
        let wire: Vec<u8> = std::iter::repeat([MARK, SLANG, 0]).take(100).flatten().collect();
        let out = books.expand(&wire, Read::Long, 4096).unwrap();
        assert!(out.cut);
        assert_eq!(out.text.chars().count(), 4096);
    }

    #[test]
    fn hostile_wire_text_is_refused_not_trusted() {
        let books = Books::default();
        let mut seed = 7u64;
        for _ in 0..20_000 {
            let mut wire = Vec::new();
            for _ in 0..seed % 40 {
                seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
                let pick = (seed >> 32) % 12;
                wire.push([0xff, 0, 1, 2, 5, 13, b' ', b'4', b'a', 0x80, 0xc3, 0xfe][pick as usize]);
            }
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
            if let Some(out) = books.expand(&wire, Read::Long, 100) {
                assert!(out.text.chars().count() <= 100);
            }
        }
    }

    #[test]
    fn no_code_means_two_things_in_the_built_in_books() {
        let mut seen = std::collections::HashSet::new();
        for (code, _) in CODE_BOOK.iter().chain(OPS_BOOK) {
            assert!(seen.insert(code), ":{code} is in both");
        }
        let books = Books::default();
        let ops = books.named("ops").unwrap();
        let wire = books.encode(":up db1 :ci ab12cd", ops, &HashMap::new()).unwrap();
        let read = books.expand(&wire, Read::Long, 4096).unwrap().text;
        assert_eq!(read, "db1 is up: I checked it just now; committed as ab12cd, not pushed");
    }
}
