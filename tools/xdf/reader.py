"""Stream Web Grid state samples from LabRecorder XDF files."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree


def read_exact(file: BinaryIO, size: int) -> bytes:
    data = file.read(size)
    if len(data) != size:
        raise ValueError("truncated XDF chunk")
    return data


def read_varint(file: BinaryIO, remaining: int) -> tuple[int, int]:
    if remaining < 2:
        raise ValueError("truncated XDF integer")
    width = read_exact(file, 1)[0]
    if width not in (1, 4, 8):
        raise ValueError(f"invalid XDF integer width: {width}")
    size = 1 + width
    if size > remaining:
        raise ValueError("truncated XDF integer")
    return int.from_bytes(read_exact(file, width), "little"), size


def read_state_chunk(file: BinaryIO, remaining: int) -> Iterator[dict]:
    count, size = read_varint(file, remaining)
    remaining -= size
    for _ in range(count):
        if remaining < 3:
            raise ValueError("truncated BciMiState sample")
        timestamp_size = read_exact(file, 1)[0]
        if timestamp_size not in (0, 8):
            raise ValueError("invalid XDF sample timestamp")
        remaining -= 1 + timestamp_size
        if remaining < 2:
            raise ValueError("truncated BciMiState sample")
        if timestamp_size:
            read_exact(file, timestamp_size)
        length, size = read_varint(file, remaining)
        remaining -= size + length
        if remaining < 0:
            raise ValueError("BciMiState sample exceeds its XDF chunk")
        position = file.tell()
        try:
            payload = json.loads(read_exact(file, length))
        except (ValueError, RecursionError) as error:
            raise ValueError(f"invalid JSON at XDF byte {position}: {error}") from error
        if not isinstance(payload, dict) or payload.get("schema") != "bcimi.state/3":
            raise ValueError(f"XDF byte {position}: expected Web Grid sample with schema bcimi.state/3")
        yield payload
    if remaining:
        raise ValueError("unexpected data at the end of a BciMiState chunk")


def state_samples(path: str | Path) -> Iterator[dict]:
    """Read Web Grid JSON samples and seek past other streams' data."""
    stream_ids = set()
    with Path(path).open("rb") as file:
        if read_exact(file, 4) != b"XDF:":
            raise ValueError("file is not XDF")
        file_size = file.seek(0, io.SEEK_END)
        file.seek(4)
        while (position := file.tell()) < file_size:
            length, size = read_varint(file, file_size - position)
            end = position + size + length
            if length < 2 or end > file_size:
                raise ValueError("invalid or truncated XDF chunk")

            tag = int.from_bytes(read_exact(file, 2), "little")
            if tag in (2, 3):
                if length < 6:
                    raise ValueError("XDF stream chunk is missing its stream ID")
                stream_id = int.from_bytes(read_exact(file, 4), "little")
                if tag == 2:
                    info = ElementTree.fromstring(read_exact(file, length - 6).rstrip(b"\0"))
                    if (info.findtext("type") == "BciMiState"
                            and info.findtext("desc/session/paradigm") == "web_grid"):
                        if (info.findtext("channel_format"), info.findtext("channel_count")) != ("string", "1"):
                            raise ValueError("BciMiState must have one string channel")
                        stream_ids.add(stream_id)
                    continue
                elif stream_id in stream_ids:
                    yield from read_state_chunk(file, length - 6)
                    continue
            file.seek(end)

    if not stream_ids:
        raise ValueError("XDF contains no Web Grid BciMiState streams")
