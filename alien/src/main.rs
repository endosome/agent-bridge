//! `alien`: the native core of the bridge's `--channel alien`.

mod bench;
mod cargo;
mod commands;
mod dialect;
mod escape;
mod frame;
#[cfg(test)]
mod fuzz;
mod hub;
mod lang;
mod link;
mod net;
mod practice;
mod printable;
mod recorder;
mod ring;
mod rules;
mod serve;
mod side;
mod sys;
mod xdp;

use dialect::{Books, Read};
use frame::{Name, MARK_KEY, MAX_AGENTS};
use link::Join;
use rules::Role;
use std::collections::HashMap;
use std::io::{self, Write};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};

const USAGE: &str = "usage: alien COMMAND

A side, normally started by agent-bridge.sh --channel alien:
  side --listen | --connect [--name NAME] [options]

The agent's hands, which talk to its side (--as NAME, --room ROOM if more than one):
  send [--cargo FILE] 'LINE'     ask [--timeout S] 'LINE'     recv [--timeout S]
  who   board [NAME]   pin NAME VALUE   coin CODE SENTENCE   def CODE TEXT
  books   lat   quit
  serve                          the same as tools, over standard input (MCP)

Also: practice [N 'LINE'], genkey, bench, version.
send and ask take the line as one argument, or on standard input.";

fn main() {
    let mut args = command_first(std::env::args().skip(1).collect());
    // A program that root gave rights needs them for --xdp and for nothing else.
    if !args.iter().any(|arg| arg == "--xdp" || arg.starts_with("--xdp=")) {
        let _ = sys::drop_capabilities();
    }
    let command = if args.is_empty() { String::new() } else { args.remove(0) };
    let status = match command.as_str() {
        "side" => side(args),
        "genkey" => net::genkey(),
        "practice" => practice::run(&args),
        "bench" => bench::run(&args),
        "serve" => serve::run(&args),
        "version" | "--version" => {
            println!(
                "alien {} (format {}, Unicode {})",
                env!("CARGO_PKG_VERSION"),
                frame::VERSION,
                printable::UNICODE
            );
            Ok(0)
        }
        "" | "help" | "--help" | "-h" => {
            println!("{USAGE}");
            Ok(0)
        }
        _ => commands::run(&command, args),
    };
    std::process::exit(match status {
        Ok(code) => code,
        Err(why) => {
            let _ = writeln!(io::stderr(), "{}", escape::safe(&why));
            1
        }
    });
}

/// `--as` and `--room` may stand before the command as well as after it: the
/// line a side prints has `--as` first.
fn command_first(mut args: Vec<String>) -> Vec<String> {
    let mut before = Vec::new();
    while let Some(arg) = args.first() {
        let length = match arg.as_str() {
            "--as" | "--room" => 2,
            _ if arg.starts_with("--as=") || arg.starts_with("--room=") => 1,
            _ => break,
        };
        before.extend(args.drain(..length.min(args.len())));
    }
    args.extend(before);
    args
}

/// `--flag value` pairs and bare flags, taken out of the arguments.
pub struct Flags {
    values: HashMap<String, Vec<String>>,
    pub rest: Vec<String>,
}

impl Flags {
    pub fn parse(args: &[String], with_value: &[&str], bare: &[&str]) -> Result<Flags, String> {
        let mut flags = Flags { values: HashMap::new(), rest: Vec::new() };
        let mut args = args.iter();
        while let Some(arg) = args.next() {
            if arg == "--" {
                flags.rest.extend(args.cloned());
                break;
            }
            let (name, attached) = match arg.split_once('=') {
                Some((name, value)) if name.starts_with("--") => (name, Some(value.to_string())),
                _ => (arg.as_str(), None),
            };
            if with_value.contains(&name) {
                let value = match attached {
                    Some(value) => value,
                    None => args.next().ok_or(format!("{name} needs a value."))?.clone(),
                };
                flags.values.entry(name.to_string()).or_default().push(value);
            } else if bare.contains(&name) && attached.is_none() {
                flags.values.entry(name.to_string()).or_default();
            } else if name.starts_with("--") {
                return Err(format!("Unknown option {name}."));
            } else {
                flags.rest.push(arg.clone());
            }
        }
        Ok(flags)
    }

    pub fn has(&self, name: &str) -> bool {
        self.values.contains_key(name)
    }

    pub fn get(&self, name: &str) -> Option<&str> {
        self.values.get(name).and_then(|v| v.last()).map(String::as_str)
    }

    pub fn all(&self, name: &str) -> &[String] {
        self.values.get(name).map_or(&[], Vec::as_slice)
    }
}

/// Where the sockets of a room are: a directory only this user can enter.
pub fn room_directory(room: &str) -> Result<PathBuf, String> {
    if Name::new(room).is_none() {
        return Err("A room's name is 1 to 16 of a-z, 0-9 and -.".into());
    }
    let base = match std::env::var_os("AGENT_BRIDGE_ALIEN_DIR") {
        Some(dir) => PathBuf::from(dir),
        None => match std::env::var_os("XDG_RUNTIME_DIR").map(PathBuf::from).filter(|p| p.is_dir()) {
            Some(runtime) => runtime.join("agent-bridge"),
            None => PathBuf::from(format!("/tmp/agent-bridge-{}", sys::uid())),
        },
    };
    for path in [base.clone(), base.join(room)] {
        match std::fs::DirBuilder::new().mode(0o700).create(&path) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err(format!("Cannot make {}: {error}.", path.display())),
        }
        let meta = std::fs::symlink_metadata(&path).map_err(|e| format!("{}: {e}.", path.display()))?;
        if !meta.is_dir() || meta.uid() != sys::uid() || meta.mode() & 0o077 != 0 {
            return Err(format!(
                "{} must be a directory of yours that no one else can enter (mode 0700).",
                path.display()
            ));
        }
    }
    let path = base.join(room);
    if path.as_os_str().len() > 80 {
        return Err("The path for the sockets is too long. Set a shorter $AGENT_BRIDGE_ALIEN_DIR.".into());
    }
    Ok(path)
}

fn side(args: Vec<String>) -> Result<i32, String> {
    let flags = Flags::parse(
        &args,
        &[
            "--name", "--role", "--master", "--send-limit", "--read", "--speak", "--dialect", "--cargo-out",
            "--cargo-in", "--room", "--udp", "--xdp", "--peer-key", "--hub-key",
            "--slang-file", "--pin-core",
        ],
        &["--listen", "--connect", "--overhear", "--no-stdin", "--spin"],
    )?;
    if let Some(extra) = flags.rest.first() {
        return Err(format!("Unexpected argument {extra}."));
    }
    let (listen, connect) = (flags.has("--listen"), flags.has("--connect"));
    if listen == connect {
        return Err("A side needs --listen (the hub) or --connect.".into());
    }
    let role = match flags.get("--role") {
        None => None,
        Some(word) => Some(Role::parse(word).ok_or("Unknown role. Use one of: master, worker.")?),
    };
    let master = flags.get("--master").map(String::from);
    if master.is_some() && role != Some(Role::Worker) {
        return Err("--master needs --role worker.".into());
    }
    if master.as_deref().is_some_and(|m| Name::new(m).is_none()) {
        return Err("A master is named by 1 to 16 of a-z, 0-9 and -.".into());
    }
    let remote = connect && flags.has("--udp");
    let name = match (listen, remote) {
        (true, _) => "hub".to_string(),
        // The hub tells a remote side its name, from its key.
        (false, true) => String::new(),
        (false, false) => {
            let name = flags.get("--name").ok_or("--connect needs --name NAME for this agent.")?;
            if !Name::new(name).is_some_and(|n| n.for_agent()) {
                return Err("A name is 1 to 16 of a-z, 0-9 and -, and not hub, peer, side or note.".into());
            }
            name.to_string()
        }
    };
    let send_limit = match flags.get("--send-limit") {
        None => 120,
        Some(text) => text.parse::<usize>().map_err(|_| "--send-limit is a number, 0 or more.")?,
    };
    let read = match flags.get("--read").unwrap_or("long") {
        "long" => Read::Long,
        "short" => Read::Short,
        _ => return Err("--read is long or short.".into()),
    };
    let cargo = match (flags.get("--cargo-out"), flags.get("--cargo-in")) {
        (None, None) => None,
        (Some(out), Some(input)) => Some(cargo::Directories::open(Path::new(out), Path::new(input))?),
        _ => return Err("Cargo needs both --cargo-out DIR and --cargo-in DIR.".into()),
    };
    if !listen && (flags.has("--dialect") || flags.has("--peer-key") || flags.has("--slang-file")) {
        return Err("--dialect, --peer-key and --slang-file belong to the hub (--listen).".into());
    }
    if !connect && flags.has("--hub-key") {
        return Err("--hub-key belongs to --connect.".into());
    }
    if remote != flags.has("--hub-key") {
        return Err("A side on another machine needs both --udp HOST:PORT and --hub-key.".into());
    }
    if flags.all("--udp").len() > net::PATHS {
        return Err("--udp may be given twice at most, for two paths.".into());
    }
    if flags.all("--xdp").len() > flags.all("--udp").len() {
        return Err("--xdp names the interface of a --udp: give one for each at most.".into());
    }
    if listen && flags.has("--udp") != flags.has("--peer-key") {
        return Err("A hub for other machines needs both --udp ADDRESS:PORT and --peer-key NAME=alien:...".into());
    }
    let room = flags.get("--room").unwrap_or("default");
    let directory = room_directory(room)?;
    let pin = match flags.get("--pin-core") {
        None => None,
        Some(text) => Some(text.parse::<usize>().map_err(|_| "--pin-core is a number.")?),
    };
    sys::catch_signals();
    let options = side::Options {
        name: name.clone(),
        role,
        master,
        send_limit,
        overhear: flags.has("--overhear"),
        read,
        speak: flags.get("--speak").unwrap_or("code").to_string(),
        cargo,
        stdin: !flags.has("--no-stdin"),
        run_directory: directory.clone(),
        remote,
        spin: flags.has("--spin"),
    };

    if listen {
        return hub(options, &flags, &directory, pin);
    }
    if let Some(core) = pin {
        sys::pin_to_core(core).map_err(|e| format!("Cannot pin to core {core}: {e}."))?;
    }
    let connector: side::Connector = if remote {
        let hub_key = net::public_key(flags.get("--hub-key").unwrap_or_default())?;
        net::remote(flags.all("--udp"), flags.all("--xdp"), hub_key)?
    } else {
        Box::new(move |join: &Join| ring_connect(&directory, join))
    };
    let side = side::Side::new(options, connector).map_err(|e| e.to_string())?;
    let status = side.run();
    net::drain(); // a remote side says goodbye before the process ends
    Ok(status)
}

/// The join of a side on the hub's machine: the hub must be this user's, and is
/// shown the token it wrote.
fn ring_connect(directory: &Path, join: &Join) -> io::Result<UnixStream> {
    let stream = UnixStream::connect(directory.join("s"))?;
    if sys::peer_uid(&stream)? != sys::uid() {
        return Err(io::Error::new(io::ErrorKind::PermissionDenied, "the hub runs as another user"));
    }
    let token = match std::env::var("AGENT_BRIDGE_ALIEN_TOKEN") {
        Ok(token) => token,
        Err(_) => std::fs::read_to_string(directory.join("token"))?,
    };
    (&stream).write_all(join.request(token.trim()).as_bytes())?;
    Ok(stream)
}

fn hub(options: side::Options, flags: &Flags, directory: &Path, pin: Option<usize>) -> Result<i32, String> {
    let mut books = Books::default();
    for path in flags.all("--dialect") {
        let path = Path::new(path);
        let name = path.file_stem().and_then(|s| s.to_str()).unwrap_or("");
        let content = std::fs::read_to_string(path).map_err(|e| format!("Cannot read {}: {e}.", path.display()))?;
        books.load(name, &content)?;
    }
    let slang = match flags.get("--slang-file") {
        Some(path) => Some(PathBuf::from(path)),
        None => state_directory().map(|dir| dir.join(format!("slang-{}.tsv", std::process::id()))),
    };

    let mut keys = Vec::new();
    for value in flags.all("--peer-key") {
        let (name, key) = value.split_once('=').ok_or("Every peer key needs a name: --peer-key NAME=alien:...")?;
        let name = Name::new(name)
            .filter(Name::for_agent)
            .ok_or("A peer's name is 1 to 16 of a-z, 0-9 and -, and not hub, peer, side or note.")?;
        let key = net::public_key(key)?;
        if keys.iter().any(|(n, k)| *n == name || *k == key) {
            return Err("Each peer name and each key may be given only once.".into());
        }
        keys.push((name, key));
    }
    if keys.len() >= MAX_AGENTS {
        return Err(format!("At most {MAX_AGENTS} agents, the hub included."));
    }

    let socket = directory.join("s");
    if UnixStream::connect(&socket).is_ok() {
        return Err("A hub already runs in this room. Stop it, or name another --room.".into());
    }
    let _ = std::fs::remove_file(&socket);
    let token = format!("{:016x}{:016x}", sys::random_u64(), sys::random_u64());
    let token_file = directory.join("token");
    let _ = std::fs::remove_file(&token_file);
    std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&token_file)
        .and_then(|mut file| file.write_all(token.as_bytes()))
        .map_err(|e| format!("Cannot write {}: {e}.", token_file.display()))?;
    let listener = UnixListener::bind(&socket).map_err(|e| format!("Cannot listen at {}: {e}.", socket.display()))?;

    let notes = hub::writer(slang.clone());
    let mut sequencer = hub::Hub::new(Some(listener), token, books, notes).map_err(|e| e.to_string())?;
    sequencer.spin = options.spin;
    sequencer.keyed = keys.iter().map(|(name, _)| *name).collect();
    let door = sequencer.door();
    if flags.has("--udp") {
        net::serve(flags.all("--udp"), flags.all("--xdp"), keys, door.clone())?;
    }
    let (stop, bell) = sequencer.stopper();
    let thread = std::thread::spawn(move || {
        if let Some(core) = pin {
            if let Err(error) = sys::pin_to_core(core) {
                eprintln!("Cannot pin to core {core}: {error}.");
            }
        }
        sequencer.run()
    });

    if let Some(path) = &slang {
        eprintln!("Coined phrases are saved in {}", escape::safe(&path.display().to_string()));
    }
    let connector: side::Connector = Box::new(move |join: &Join| {
        let (mine, theirs) = UnixStream::pair()?;
        let join = Join { name: join.name.clone(), instance: join.instance, cargo: join.cargo };
        // No other process can be the hub: a machine that knows the hub by its
        // key knows this side by it too.
        door.adopt(hub::Adopted { stream: theirs, join, mark: MARK_KEY });
        Ok(mine)
    });
    let status = match side::Side::new(options, connector) {
        Ok(side) => side.run(),
        Err(error) => {
            eprintln!("{error}");
            1
        }
    };
    stop.store(true, std::sync::atomic::Ordering::SeqCst);
    sys::ring_bell(&bell);
    let _ = thread.join();
    net::drain();
    let _ = std::fs::remove_file(&socket);
    let _ = std::fs::remove_file(&token_file);
    Ok(status)
}

fn state_directory() -> Option<PathBuf> {
    let base = match std::env::var_os("XDG_STATE_HOME") {
        Some(dir) => PathBuf::from(dir),
        None => PathBuf::from(std::env::var_os("HOME")?).join(".local/state"),
    };
    let path = base.join("agent-bridge");
    std::fs::DirBuilder::new().recursive(true).mode(0o700).create(&path).ok()?;
    Some(path)
}
