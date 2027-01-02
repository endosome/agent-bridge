//! Files beside lines. A side touches two directories and nothing else: one for
//! files that leave, one for files that arrive. A name has no slash, only
//! regular files with one name are read, and nothing is ever run or opened.

use crate::frame::{Name, MAX_CARGO};
use crate::sys;
use std::fs::File;
use std::io::{Read, Write};
use std::os::fd::OwnedFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

const TOTAL: usize = 64 << 20; // each way, for one run

pub struct Directories {
    out: OwnedFd,
    input: OwnedFd,
    sent: usize,
    stored: usize,
}

fn directory(path: &Path) -> Result<OwnedFd, String> {
    std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY)
        .open(path)
        .map(OwnedFd::from)
        .map_err(|error| format!("Cannot use the cargo directory {}: {error}.", path.display()))
}

pub fn digest(data: &[u8]) -> [u8; 32] {
    let mut out = [0u8; 32];
    out.copy_from_slice(ring::digest::digest(&ring::digest::SHA256, data).as_ref());
    out
}

pub fn size_text(bytes: usize) -> String {
    match bytes {
        0..=999 => format!("{bytes} B"),
        1000..=999_999 => format!("{} kB", bytes.div_ceil(1000)),
        _ => format!("{:.1} MB", bytes as f64 / 1e6),
    }
}

impl Directories {
    pub fn open(out: &Path, input: &Path) -> Result<Directories, String> {
        Ok(Directories { out: directory(out)?, input: directory(input)?, sent: 0, stored: 0 })
    }

    /// The bytes of a file that may leave.
    pub fn read(&mut self, name: &str) -> Result<Vec<u8>, String> {
        if name.is_empty() || name.contains('/') || name == "." || name == ".." {
            return Err("A cargo file is named without a path: it is in the directory for files that leave.".into());
        }
        let fd = sys::open_in(&self.out, name, libc::O_RDONLY)
            .map_err(|error| format!("Cannot read {name} in the directory for files that leave: {error}."))?;
        let mut file = File::from(fd);
        let meta = file.metadata().map_err(|error| error.to_string())?;
        if !meta.is_file() || meta.nlink() != 1 {
            return Err(format!("{name} is not a plain file, or is linked elsewhere."));
        }
        let mut data = Vec::new();
        (&mut file)
            .take(MAX_CARGO as u64 + 1)
            .read_to_end(&mut data)
            .map_err(|error| error.to_string())?;
        if data.len() > MAX_CARGO {
            return Err(format!("{name} is larger than {}.", size_text(MAX_CARGO)));
        }
        if self.sent + data.len() > TOTAL {
            return Err("This side has sent all the cargo it may in one run.".into());
        }
        self.sent += data.len();
        Ok(data)
    }

    /// Stores what arrived under a name made here, and says which.
    pub fn store(&mut self, from: Name, tag: Name, data: &[u8]) -> Result<String, String> {
        if self.stored + data.len() > TOTAL {
            return Err("over the limit of this side".into());
        }
        for count in 1..=999 {
            let name = format!("{from}-{tag}-{count}");
            let flags = libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL;
            match sys::open_in(&self.input, &name, flags) {
                Ok(fd) => {
                    File::from(fd).write_all(data).map_err(|error| format!("not stored: {error}"))?;
                    self.stored += data.len();
                    return Ok(name);
                }
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {}
                Err(error) => return Err(format!("not stored: {error}")),
            }
        }
        Err("not stored: too many files with this name".into())
    }
}
