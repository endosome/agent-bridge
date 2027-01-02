//! `alien serve`: the commands as tools of a process that stays running, so
//! that no program is started for a line. The protocol is MCP: JSON-RPC 2.0,
//! one message a line, over standard input and output.

use crate::commands::{exchange, Target};
use crate::Flags;
use serde_json::{json, Value};
use std::io::{BufRead, Write};
use std::os::unix::net::UnixStream;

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

struct Server {
    target: Target,
    side: Option<UnixStream>,
    spin: bool,
}

impl Server {
    fn call(&mut self, name: &str, arguments: &Value) -> Result<(String, bool), String> {
        if !TOOLS.iter().any(|tool| tool.0 == name) {
            return Err(format!("Unknown tool {name}."));
        }
        let mut request = arguments.as_object().cloned().unwrap_or_default();
        request.insert("cmd".into(), json!(name));
        if matches!(name, "recv" | "ask") && request.get("timeout").is_none_or(Value::is_null) {
            request.insert("timeout".into(), json!(WAIT_SECONDS));
        }
        let request = Value::Object(request);
        let stream = match &mut self.side {
            Some(stream) => stream,
            None => self.side.insert(self.target.connect()?),
        };
        let answer = exchange(stream, &request, self.spin).inspect_err(|_| self.side = None)?;
        let text: Vec<&str> = ["out", "err"]
            .iter()
            .flat_map(|key| answer[*key].as_array().into_iter().flatten())
            .filter_map(Value::as_str)
            .collect();
        // 2: nothing new, or not every answer yet: no failure of the tool.
        let failed = answer["code"].as_i64().is_none_or(|code| code == 1 || code == 4);
        Ok((text.join("\n"), failed))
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
                    self.call(name, &message["params"]["arguments"]).unwrap_or_else(|why| (why, true));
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
    let mut server = Server { target: Target::from(&flags), side: None, spin: flags.has("--spin") };
    let mut out = std::io::stdout();
    let mut input = std::io::BufReader::new(std::io::stdin().lock());
    let mut line = String::new();
    loop {
        // What the reader already holds would not show on the descriptor.
        if server.spin && input.buffer().is_empty() {
            crate::sys::spin_until_readable(0);
        }
        line.clear();
        if !matches!(input.read_line(&mut line), Ok(length) if length > 0) {
            break;
        }
        let Ok(message) = serde_json::from_str::<Value>(&line) else { continue };
        if let Some(answer) = server.handle(&message) {
            if writeln!(out, "{answer}").and_then(|_| out.flush()).is_err() {
                break;
            }
        }
    }
    Ok(0)
}
