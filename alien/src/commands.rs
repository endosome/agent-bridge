//! The agent's commands. Each talks to the agent's resident side over a socket
//! in the room's directory.

use crate::{room_directory, Flags};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, IsTerminal, Read, Write};
use std::os::unix::net::UnixStream;

/// Which side of this user's to talk to.
pub struct Target {
    pub name: Option<String>,
    pub room: String,
}

impl Target {
    pub fn from(flags: &Flags) -> Target {
        let env = |name: &str| std::env::var(name).ok().filter(|v| !v.is_empty());
        Target {
            name: flags.get("--as").map(String::from).or_else(|| env("ALIEN_AS")),
            room: flags.get("--room").map(String::from).or_else(|| env("ALIEN_ROOM")).unwrap_or("default".into()),
        }
    }

    pub fn connect(&self) -> Result<UnixStream, String> {
        let directory = room_directory(&self.room)?;
        if let Some(name) = &self.name {
            if crate::frame::Name::new(name).is_none() {
                return Err("--as takes the name of a side.".into());
            }
            return UnixStream::connect(directory.join(format!("{name}.ctl")))
                .map_err(|_| format!("No side called {name} is running. Start it first."));
        }
        let mut live = Vec::new();
        for entry in std::fs::read_dir(&directory).map_err(|e| e.to_string())?.flatten() {
            let path = entry.path();
            if path.extension().is_some_and(|e| e == "ctl") {
                if let Ok(stream) = UnixStream::connect(&path) {
                    let name = path.file_stem().and_then(|s| s.to_str()).unwrap_or("?").to_string();
                    live.push((name, stream));
                }
            }
        }
        match live.len() {
            1 => Ok(live.remove(0).1),
            0 => Err("No side is running. Start it first: agent-bridge.sh --channel alien.".into()),
            _ => {
                let mut names: Vec<&str> = live.iter().map(|(name, _)| name.as_str()).collect();
                names.sort();
                Err(format!("Several sides run here: {}. Say which with --as NAME.", names.join(", ")))
            }
        }
    }
}

/// One request and its answer on an open connection.
pub fn exchange(stream: &mut UnixStream, request: &Value) -> Result<Value, String> {
    ask(stream, request)?;
    answer(stream)
}

fn gone<E>(_: E) -> String {
    "The side stopped.".into()
}

pub fn ask(stream: &mut UnixStream, request: &Value) -> Result<(), String> {
    stream.write_all(format!("{request}\n").as_bytes()).map_err(gone)
}

pub fn answer(stream: &mut UnixStream) -> Result<Value, String> {
    let mut answer = String::new();
    BufReader::new(stream).read_line(&mut answer).map_err(gone)?;
    serde_json::from_str(&answer).map_err(gone)
}

fn seconds(flags: &Flags) -> Result<Option<u64>, String> {
    flags
        .get("--timeout")
        .map(|text| text.parse::<u64>().map_err(|_| "--timeout is a number of seconds.".to_string()))
        .transpose()
}

/// The one line of `send` and `ask`: one argument, or standard input. So an
/// unquoted `*` or `#` cannot silently change it.
fn one_line(rest: &[String]) -> Result<String, String> {
    match rest {
        [line] => Ok(line.clone()),
        [] if !std::io::stdin().is_terminal() => {
            let mut text = String::new();
            std::io::stdin().take(1 << 20).read_to_string(&mut text).map_err(|e| e.to_string())?;
            let text = text.strip_suffix('\n').unwrap_or(&text);
            Ok(text.to_string())
        }
        [] => Err("Give the line as one argument, quoted, or on standard input.".into()),
        _ => Err("The line is one argument: quote it, as in 'bob ?ready can you start'.".into()),
    }
}

fn pair(rest: &[String], usage: &str) -> Result<(String, String), String> {
    match rest {
        [first, second] => Ok((first.clone(), second.clone())),
        _ => Err(format!("Usage: {usage}")),
    }
}

pub fn run(command: &str, args: Vec<String>) -> Result<i32, String> {
    let flags = Flags::parse(&args, &["--as", "--room", "--timeout", "--cargo"], &[])?;
    let none = |usage: &str| {
        if flags.rest.is_empty() {
            Ok(())
        } else {
            Err(format!("Usage: {usage}"))
        }
    };
    let request = match command {
        "send" => json!({"cmd": "send", "line": one_line(&flags.rest)?, "cargo": flags.get("--cargo")}),
        "ask" => json!({"cmd": "ask", "line": one_line(&flags.rest)?, "cargo": flags.get("--cargo"),
                        "timeout": seconds(&flags)?}),
        "recv" => {
            none("alien recv [--timeout SECONDS]")?;
            json!({"cmd": "recv", "timeout": seconds(&flags)?})
        }
        "who" | "lat" | "books" | "quit" => {
            none(&format!("alien {command}"))?;
            json!({ "cmd": command })
        }
        "board" => match flags.rest.as_slice() {
            [] => json!({"cmd": "board"}),
            [name] => json!({"cmd": "board", "name": name}),
            _ => return Err("Usage: alien board [NAME]".into()),
        },
        "pin" => {
            let (name, value) = pair(&flags.rest, "alien pin NAME 'VALUE'")?;
            json!({"cmd": "pin", "name": name, "value": value})
        }
        "coin" => {
            let (code, sentence) = pair(&flags.rest, "alien coin CODE 'SENTENCE with {n} holes'")?;
            json!({"cmd": "coin", "code": code, "sentence": sentence})
        }
        "def" => {
            let (code, value) = pair(&flags.rest, "alien def CODE 'TEXT'")?;
            json!({"cmd": "def", "code": code, "value": value})
        }
        _ => return Err(format!("Unknown command {command}. Try alien help.")),
    };
    let mut stream = Target::from(&flags).connect()?;
    let answer = match exchange(&mut stream, &request) {
        Ok(answer) => answer,
        // The side may have sent it before it went.
        Err(why) if matches!(command, "send" | "ask" | "pin" | "coin") => {
            let _ = writeln!(std::io::stderr(), "{why} It is not known whether this was sent.");
            return Ok(crate::side::UNKNOWN);
        }
        Err(why) => return Err(why),
    };
    let lines = |key: &str| answer[key].as_array().into_iter().flatten().filter_map(Value::as_str);
    let mut out = std::io::stdout();
    for line in lines("out") {
        // A reader that went away is not an error of ours.
        if writeln!(out, "{line}").is_err() {
            break;
        }
    }
    for line in lines("err") {
        let _ = writeln!(std::io::stderr(), "{line}");
    }
    Ok(answer["code"].as_i64().unwrap_or(1) as i32)
}
