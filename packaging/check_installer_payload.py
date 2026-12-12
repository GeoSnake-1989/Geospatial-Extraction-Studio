"""Compare decompressed NSIS zlib payloads with staging without executing setup."""
import hashlib
from pathlib import Path
import struct
import sys
import zlib


def payloads(path):
    with path.open("rb") as stream:
        start = stream.read(1024 * 1024).index(b"\xef\xbe\xad\xdeNullsoftInst") - 4
        stream.seek(start + 24)
        end = start + int.from_bytes(stream.read(4), "little") - 4
        if end + 4 != path.stat().st_size:
            raise ValueError("Unexpected NSIS package length")
        first = True
        while stream.tell() < end:
            size, = struct.unpack("<I", stream.read(4))
            packed = size >> 31
            size &= 0x7fffffff
            if stream.tell() + size > end:
                raise ValueError("Invalid NSIS block length")
            digest = hashlib.sha256()
            decoder = zlib.decompressobj(-15) if packed else None
            while size:
                block = stream.read(min(size, 65536))
                if not block:
                    raise ValueError("Incomplete installer")
                size -= len(block)
                digest.update(decoder.decompress(block) if decoder else block)
            if decoder and not decoder.eof:
                raise ValueError("Truncated compressed block")
            if not first:
                yield digest.hexdigest()
            first = False


def verify(installer, staged):
    found = set(payloads(installer))
    files = [p for p in staged.rglob("*") if p.is_file()]
    if not files or not (staged / "GeospatialExtractionStudio.exe").is_file():
        raise ValueError("Missing application staging tree")
    for path in files:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() not in found:
                raise ValueError(f"Installer lacks expected content for {path.relative_to(staged)}")
    print(f"Verified installer payload content for {len(files)} staged files")


if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path(sys.argv[2]))
