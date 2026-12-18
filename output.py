import os
import re
import sys
import threading
import time
from contextlib import contextmanager

_PCT = re.compile(r"(\d+)%")


def _safe(label):
    return re.sub(r"[^\w.\-]", "_", label)


class _Sink:
    """Collects one router's output. Complete lines go to the console with
    a [router] prefix and to that router's log file."""

    def __init__(self, label, parent, path):
        self.label = label
        self.parent = parent
        self.buf = ""
        self.bucket = -1
        self.last_pct = -1
        self.file = open(path, "a", encoding="utf-8")

    def _emit(self, line):
        self.parent.emit(self.label, line)
        self.file.write(f"[{time.strftime('%H:%M:%S')}] {line}\n")
        self.file.flush()

    def write(self, text):
        if not text:
            return
        if text.startswith("\r"):          # progress bar: show every 25%
            match = _PCT.search(text)
            if match:
                pct = int(match.group(1))
                if pct < self.last_pct:
                    self.bucket = -1
                self.last_pct = pct
                if pct // 25 != self.bucket:
                    self.bucket = pct // 25
                    self._emit(f"  transfer {pct}%")
            return
        self.buf += text
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                self._emit(line.rstrip())

    def flush_partial(self):
        if self.buf.strip():
            self._emit(self.buf.rstrip())
        self.buf = ""

    def close(self):
        self.flush_partial()
        self.file.close()


class ThreadOutput:
    """Replaces sys.stdout. Threads bound to a router print into that
    router's sink, every other thread prints normally."""

    def __init__(self, real, log_dir):
        self.real = real
        self.log_dir = log_dir
        self.lock = threading.Lock()
        self.sinks = {}
        self.threads = {}
        self.stamp = time.strftime("%Y%m%d_%H%M%S")
        os.makedirs(log_dir, exist_ok=True)

    def emit(self, label, line):
        with self.lock:
            self.real.write(f"[{label}] {line}\n")
            self.real.flush()

    def write(self, text):
        sink = self.threads.get(threading.get_ident())
        if sink is not None:
            sink.write(text)
        else:
            with self.lock:
                self.real.write(text)
        return len(text)

    def flush(self):
        with self.lock:
            self.real.flush()

    def __getattr__(self, name):
        return getattr(self.real, name)

    def sink(self, label):
        if label not in self.sinks:
            path = os.path.join(self.log_dir,
                                f"{_safe(label)}_{self.stamp}.log")
            self.sinks[label] = _Sink(label, self, path)
        return self.sinks[label]

    @contextmanager
    def bind(self, label):
        sink = self.sink(label)
        tid = threading.get_ident()
        previous = self.threads.get(tid)
        self.threads[tid] = sink
        try:
            yield
        finally:
            sink.flush_partial()
            if previous is None:
                self.threads.pop(tid, None)
            else:
                self.threads[tid] = previous

    def close(self):
        for sink in self.sinks.values():
            try:
                sink.close()
            except Exception:
                pass