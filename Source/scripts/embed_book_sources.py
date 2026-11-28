"""Generate the compressed Python module used for kernel-only test deployments."""

from __future__ import annotations

import argparse
import base64
import textwrap
import zlib
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    compressed = zlib.compress(args.input.read_bytes(), level=9)
    encoded = base64.b85encode(compressed).decode("ascii")
    chunks = textwrap.wrap(encoded, width=100)
    body = "\n".join(f'    b"{chunk}"' for chunk in chunks)
    generated = (
        '"""Generated compressed copy of the bundled Legado source collection."""\n\n'
        "import base64\n"
        "import zlib\n\n"
        "_COMPRESSED_SOURCE_DATA = (\n"
        f"{body}\n"
        ")\n\n\n"
        "def load_builtin_source_bytes() -> bytes:\n"
        "    return zlib.decompress(base64.b85decode(_COMPRESSED_SOURCE_DATA))\n"
    )
    args.output.write_text(generated, encoding="ascii", newline="\n")


if __name__ == "__main__":
    main()
