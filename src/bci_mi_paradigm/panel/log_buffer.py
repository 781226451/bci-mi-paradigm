"""A bounded log mirror with a cursor independent of the run."""

from collections import deque
from threading import Lock

from loguru import logger


class LogBuffer:
    def __init__(self, level: str = "INFO") -> None:
        self._lock = Lock()
        self._lines: deque[tuple[int, str]] = deque(maxlen=400)
        self._sequence = 0
        self._sink = logger.add(
            lambda message: self.append(str(message).rstrip("\n")), level=level,
            format="{time:HH:mm:ss} | {level: <7} | {message}", colorize=False,
        )

    def append(self, line: str) -> None:
        with self._lock:
            self._sequence += 1
            self._lines.append((self._sequence, line))

    def since(self, sequence: int) -> tuple[list[str], int]:
        with self._lock:
            return [line for seq, line in self._lines if seq > sequence], self._sequence

    def close(self) -> None:
        logger.remove(self._sink)
