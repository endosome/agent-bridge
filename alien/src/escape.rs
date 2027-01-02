//! Output escapes exactly what `safe()` in `agent_bridge/core.py` escapes, so a
//! received line never moves the cursor or spans two lines.

use crate::printable::UNPRINTABLE;

pub fn printable(c: char) -> bool {
    let code = c as u32;
    if (0x20..0x7f).contains(&code) {
        return true;
    }
    UNPRINTABLE
        .binary_search_by(|&(first, last)| {
            if last < code {
                std::cmp::Ordering::Less
            } else if first > code {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_err()
}

/// As Python's `ascii()` writes what it will not print.
pub fn safe(text: &str) -> String {
    use std::fmt::Write;
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        if printable(c) {
            out.push(c);
            continue;
        }
        let code = c as u32;
        let _ = match c {
            '\t' => write!(out, "\\t"),
            '\n' => write!(out, "\\n"),
            '\r' => write!(out, "\\r"),
            _ if code <= 0xff => write!(out, "\\x{code:02x}"),
            _ if code <= 0xffff => write!(out, "\\u{code:04x}"),
            _ => write!(out, "\\U{code:08x}"),
        };
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn as_python_escapes() {
        assert_eq!(safe("red \x1b[31m \t \x07 \u{2028} café back\\slash"),
                   "red \\x1b[31m \\t \\x07 \\u2028 café back\\slash");
        assert_eq!(safe("\u{a0}\u{ad}\u{200b}\u{e000}\u{f0000}\u{1F600}"),
                   "\\xa0\\xad\\u200b\\ue000\\U000f0000\u{1F600}");
    }
}
