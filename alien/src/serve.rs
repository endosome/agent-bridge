//! `alien serve`: the commands as tools of a process that stays running, so
//! that no program is started for a line. The protocol is MCP: JSON-RPC 2.0,
//! one message a line, over standard input and output.

use crate::commands::{answer, ask, Target};
use crate::{sys, Flags};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::io::Write;
use std::net::Shutdown;
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;
use std::time::Duration;

const PROTOCOL: &str = "2025-06-18";

/// Name, what it does, and its arguments as (name, type, required, about).
type Tool = (&'static str, &'static str, &'static [(&'static str, &'static str, bool, &'static str)]);

const TOOLS: &[Tool] = &[
    (
        "send",
        "Send one line to other agents: '<to> <verb><tag> <text>', such as 'bob !lint run ruff on src'. \
Verbs: ? ask, ! task, = answer, % answer not checked, # I take it, + done with evidence, - blocked, \
~ fyi, . finished. Returns when the hub has numbered it.",
        &[
            ("line", "string", true, "the line"),
            ("cargo", "string", false, "a file name in the directory for files that leave"),
        ],
    ),
    (
        "ask",
        "Send a ? or ! line and wait for the answers, returned together.",
        &[("line", "string", true, "the line"), ("timeout", "integer", false, "seconds, if the line has no /N")],
    ),
    (
        "recv",
        "Wait for received lines and return them. Returns at once if lines wait.",
        &[("timeout", "integer", false, "seconds to wait, 45 if not given")],
    ),
    ("who", "Who is connected, and whether they are listening or busy.", &[]),
    ("board", "Read the facts pinned on the board.", &[("name", "string", false, "one pin")]),
    (
        "pin",
        "Pin a fact on the board, for late joiners too. It wakes nobody and carries no authority.",
        &[("name", "string", true, "1-16 of a-z 0-9 -"), ("value", "string", true, "at most 200 characters")],
    ),
    (
        "coin",
        "Add a phrase for everyone in this session: a code and the sentence it stands for, with holes \
{n} number, {p} path, {c} commit, {t} text.",
        &[("code", "string", true, "1-16 of a-z 0-9 -"), ("sentence", "string", true, "the sentence")],
    ),
    (
        "def",
        "Private shorthand: your :code is replaced by the text before sending.",
        &[("code", "string", true, "1-16 of a-z 0-9 -"), ("value", "string", true, "the text")],
    ),
    ("books", "List the phrasebooks and their :codes.", &[]),
    ("lat", "How long lines take, stage by stage.", &[]),
];

fn tools() -> Value {
    let list: Vec<Value> = TOOLS
        .iter()
        .map(|(name, about, arguments)| {
            let properties: serde_json::Map<String, Value> = arguments
                .iter()
                .map(|(name, kind, _, about)| (name.to_string(), json!({"type": kind, "description": about})))
                .collect();
            let required: Vec<&str> = arguments.iter().filter(|a| a.2).map(|a| a.0).collect();
            json!({"name": name, "description": about,
                   "inputSchema": {"type": "object", "properties": properties, "required": required}})
        })
        .collect();
    json!({ "tools": list })
}

/// Messages from the client. They are read while a call waits, too: one may
/// say that nobody wants its answer any more.
struct Input {
    bytes: Vec<u8>,
    messages: VecDeque<Value>,
    ended: bool,
}

impl Input {
    /// Reads once. True: the call with this id was cancelled. A cancelled call that
    /// has not begun is forgotten here.
    fn read(&mut self, running: Option<&Value>) -> bool {
        let mut buffer = [0u8; 65536];
        let length = sys::read_some(0, &mut buffer);
        self.ended = length == 0;
        if self.ended && !self.bytes.is_empty() {
            self.bytes.push(b'\n');
        }
        self.bytes.extend_from_slice(&buffer[..length]);
        let mut cancelled = false;
        while let Some(end) = self.bytes.iter().position(|&byte| byte == b'\n') {
            let line: Vec<u8> = self.bytes.drain(..=end).collect();
            let Ok(message) = serde_json::from_slice::<Value>(&line) else { continue };
            if message["method"] == "notifications/cancelled" {
                let id = &message["params"]["requestId"];
                cancelled |= !id.is_null() && running == Some(id);
                self.messages.retain(|waiting| waiting.get("id") != Some(id));
            } else {
                self.messages.push_back(message);
            }
        }
        cancelled
    }
}

/// What a call ended with.
enum End {
    Answer(Value),
    Nobody, // cancelled, or the client is gone
}

struct Server {
    target: Target,
    side: Option<UnixStream>,
    spin: bool,
    input: Input,
    /// Lines that a side handed over just as their call was cancelled.
    held: Option<String>,
    deserted: bool, // nobody reads what this writes
}

impl Server {
    /// Waits for the side's answer, and for news of the client. That news goes
    /// first: an answer to a cancelled call would be thrown away by the client.
    /// `taking`: the answer brings lines, and a client that has closed its end is
    /// leaving and may not read them.
    fn wait(&mut self, id: &Value, taking: bool) -> Result<End, String> {
        let Some(side) = &mut self.side else { return Err("The side stopped.".into()) };
        loop {
            if taking && self.input.ended {
                return Ok(End::Nobody);
            }
            let watched = [
                (side.as_raw_fd(), libc::POLLIN),
                (1, 0),
                // Input that has ended stays readable for ever.
                (if self.input.ended { -1 } else { 0 }, libc::POLLIN),
            ];
            let found = sys::wait_for(&watched, self.spin);
            self.deserted = found[1] != 0;
            if self.deserted || (found[2] != 0 && self.input.read(Some(id))) {
                return Ok(End::Nobody);
            }
            if found[0] != 0 && !(taking && self.input.ended) {
                return answer(side).map(End::Answer);
            }
        }
    }

    /// Lets go of the side, as a killed command does: lines not handed over stay
    /// with it. If it has just handed them over, its answer is here already.
    fn abandon(&mut self) -> Option<Value> {
        let mut side = self.side.take()?;
        let _ = side.shutdown(Shutdown::Write);
        let _ = side.set_read_timeout(Some(Duration::from_secs(2)));
        answer(&mut side).ok()
    }

    /// Nothing: nobody waits for the result.
    fn call(&mut self, id: &Value, name: &str, arguments: &Value) -> Result<Option<(String, bool)>, String> {
        if !TOOLS.iter().any(|tool| tool.0 == name) {
            return Err(format!("Unknown tool {name}."));
        }
        let mut request = arguments.as_object().cloned().unwrap_or_default();
        request.insert("cmd".into(), json!(name));
        let taking = matches!(name, "recv" | "ask");
        if taking && request.get("timeout").is_none_or(Value::is_null) {
            request.insert("timeout".into(), json!(WAIT_SECONDS));
        }
        if name == "recv" {
            if let Some(lines) = self.held.take() {
                return Ok(Some((lines, false)));
            }
        }
        let request = Value::Object(request);
        let stream = match &mut self.side {
            Some(stream) => stream,
            None => self.side.insert(self.target.connect()?),
        };
        let end = ask(stream, &request).and_then(|_| self.wait(id, taking)).inspect_err(|_| self.side = None)?;
        let text = |answer: &Value, keys: &[&str]| {
            let lines = keys.iter().flat_map(|key| answer[*key].as_array().into_iter().flatten());
            lines.filter_map(Value::as_str).collect::<Vec<_>>().join("\n")
        };
        let answer = match end {
            End::Answer(answer) => answer,
            End::Nobody => {
                let late = self.abandon().filter(|_| taking);
                let lines = late.map(|answer| text(&answer, &["out"])).filter(|lines| !lines.is_empty());
                if let Some(lines) = lines {
                    let held = self.held.take().map(|held| held + "\n").unwrap_or_default();
                    self.held = Some(held + &lines);
                }
                return Ok(None);
            }
        };
        // 2: nothing new, or not every answer yet: no failure of the tool.
        let failed = answer["code"].as_i64().is_none_or(|code| code == 1 || code == 4);
        Ok(Some((text(&answer, &["out", "err"]), failed)))
    }

    fn handle(&mut self, message: &Value) -> Option<Value> {
        let id = message.get("id")?.clone(); // a notification wants no answer
        let result = match message["method"].as_str().unwrap_or("") {
            "initialize" => Ok(json!({
                "protocolVersion": message["params"]["protocolVersion"].as_str().unwrap_or(PROTOCOL),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "alien", "version": env!("CARGO_PKG_VERSION")},
                "instructions": crate::side::RULES,
            })),
            "ping" => Ok(json!({})),
            "tools/list" => Ok(tools()),
            "tools/call" => {
                let name = message["params"]["name"].as_str().unwrap_or("");
                let (text, failed) =
                    self.call(&id, name, &message["params"]["arguments"]).unwrap_or_else(|why| Some((why, true)))?;
                Ok(json!({"content": [{"type": "text", "text": text}], "isError": failed}))
            }
            _ => Err(json!({"code": -32601, "message": "Method not found"})),
        };
        Some(match result {
            Ok(result) => json!({"jsonrpc": "2.0", "id": id, "result": result}),
            Err(error) => json!({"jsonrpc": "2.0", "id": id, "error": error}),
        })
    }
}

/// How long a wait lasts when a tool call names none: shorter than an MCP
/// client's patience, or lines would be handed to a caller that has gone.
const WAIT_SECONDS: u64 = 45;

pub fn run(args: &[String]) -> Result<i32, String> {
    let flags = Flags::parse(args, &["--as", "--room"], &["--spin"])?;
    let input = Input { bytes: Vec::new(), messages: VecDeque::new(), ended: false };
    let mut server =
        Server { target: Target::from(&flags), side: None, spin: flags.has("--spin"), input, held: None, deserted: false };
    let mut out = std::io::stdout();
    loop {
        let Some(message) = server.input.messages.pop_front() else {
            if server.input.ended {
                break;
            }
            if server.spin {
                sys::wait_for(&[(0, libc::POLLIN)], true);
            }
            server.input.read(None);
            continue;
        };
        if let Some(answer) = server.handle(&message) {
            if writeln!(out, "{answer}").and_then(|_| out.flush()).is_err() {
                break;
            }
        }
        if server.deserted {
            break;
        }
    }
    if let Some(lines) = server.held {
        eprintln!("The client left before it read these lines:\n{lines}");
    }
    Ok(0)
}
