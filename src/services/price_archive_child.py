"""Reads the Yu-Gi-Oh! prices out of one TCGCSV archive day, in a process of its own: unpacking needs up to half a
gigabyte of memory for some seconds. Started by ``price_archive_import.py``, in the packaged app through ``main.py``.

The archive comes on standard input. Answers with ``{"<set>": [the price rows as TCGCSV sent them]}``.
"""

import io
import json
import re
import sys

MAX_ARCHIVE = 1024 ** 3  # unpacked, all games; a day has 54 to 86 MB
MAX_SET = 20 * 1024 ** 2
MAX_SETS = 10_000
MAX_MEMORY = 3 * 1024 ** 3


def run() -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY, MAX_MEMORY))  # not on macOS and Windows
    except (ImportError, ValueError, OSError):
        pass
    import py7zr
    from py7zr.io import BytesIOFactory

    with py7zr.SevenZipFile(io.BytesIO(sys.stdin.buffer.read())) as archive:
        files = archive.list()
        # <day>/<game>/<set>/prices; 2 is Yu-Gi-Oh!
        wanted = {f.filename: m.group(1) for f in files if (m := re.fullmatch(r"\d{4}-\d{2}-\d{2}/2/(\d{1,9})/prices", f.filename))}
        if sum(f.uncompressed for f in files) > MAX_ARCHIVE or len(wanted) > MAX_SETS:
            raise SystemExit("the archive is much larger than a day of prices")
        factory = BytesIOFactory(MAX_SET)
        archive.extract(targets=list(wanted), factory=factory)
    sets = {number: json.loads(factory.products[name].read())["results"] for name, number in wanted.items() if name in factory.products}
    sys.stdout.write(json.dumps(sets))


if __name__ == "__main__":
    run()
