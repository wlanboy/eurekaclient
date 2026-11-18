# logstream.py
"""Liefert das Ende einer Logdatei und folgt ihr danach (wie tail -f, rotationsfest)."""
import asyncio
import os
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

CHUNK_SIZE = 64 * 1024


def read_tail(path: Path, lines: int) -> tuple[str, int, int]:
    """Gibt die letzten `lines` Zeilen, die Leseposition und den Inode zurück."""
    with open(path, "rb") as f:
        tail = b"".join(deque(f, maxlen=lines)) if lines > 0 else b""
        f.seek(0, os.SEEK_END)
        return tail.decode("utf-8", errors="replace"), f.tell(), os.fstat(f.fileno()).st_ino


def read_from(path: Path, position: int) -> tuple[str, int]:
    """Liest ab `position` höchstens CHUNK_SIZE Bytes und gibt Text und neue Position zurück."""
    with open(path, "rb") as f:
        f.seek(position)
        chunk = f.read(CHUNK_SIZE)
        return chunk.decode("utf-8", errors="replace"), f.tell()


async def follow_log(
    path: Path,
    tail_lines: int,
    is_disconnected: Callable[[], Awaitable[bool]],
    poll_interval: float = 1.0,
) -> AsyncIterator[str]:
    """Streamt das Ende der Datei und danach neue Inhalte, bis der Client die Verbindung trennt.

    Nach einer Rotation (anderer Inode oder Datei kleiner als die Leseposition) wird die neue
    Datei von vorne gelesen.
    """
    tail, position, inode = await asyncio.to_thread(read_tail, path, tail_lines)
    if tail:
        yield tail

    while not await is_disconnected():
        try:
            stat = path.stat()
        except FileNotFoundError:
            await asyncio.sleep(poll_interval)
            continue

        if stat.st_ino != inode or stat.st_size < position:
            inode, position = stat.st_ino, 0

        if stat.st_size > position:
            chunk, position = await asyncio.to_thread(read_from, path, position)
            if chunk:
                yield chunk
                continue

        await asyncio.sleep(poll_interval)
