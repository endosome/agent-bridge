"""Writes src/printable.rs from Python's str.isprintable, which received lines
are escaped by. Run with the Python whose Unicode version is to be matched:

    python3 -I alien/tools/printable.py > alien/src/printable.rs"""
import sys
import unicodedata

ranges = []
for code in range(0x110000):
    if not chr(code).isprintable():
        if ranges and ranges[-1][1] == code - 1:
            ranges[-1][1] = code
        else:
            ranges.append([code, code])

out = sys.stdout
out.write("//! Made by tools/printable.py. Do not edit.\n")
out.write("//! The code points Python's `str.isprintable` rejects.\n\n")
out.write(f'pub const UNICODE: &str = "{unicodedata.unidata_version}";\n\n')
out.write("#[rustfmt::skip]\n")
out.write("pub const UNPRINTABLE: &[(u32, u32)] = &[\n")
for start in range(0, len(ranges), 4):
    row = " ".join(f"(0x{a:x}, 0x{b:x})," for a, b in ranges[start:start + 4])
    out.write(f"    {row}\n")
out.write("];\n")
