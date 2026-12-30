"""Session-local application payload counters, sampled once per second."""
from collections import deque
import math
import threading
import time


class Metrics:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.started = clock()
        self.lock = threading.Lock()
        self.buckets = deque(maxlen=1802)
        self.tx = self.rx = self.requests = self.failed = self.active = 0
        self.beats = deque(maxlen=1802)
        self.last = None
        self.peer = None

    def enter(self):
        with self.lock:
            self.active += 1

    def transfer(self, tx, rx, failed=False, *, final=False):
        with self.lock:
            self.active -= int(final)
            self.tx += tx
            self.rx += rx
            self.requests += int(final)
            self.failed += int(failed)
            second = int(self.clock())
            if not self.buckets or self.buckets[-1][0] != second:
                self.buckets.append([second, 0, 0, 0])
            bucket = self.buckets[-1]
            bucket[1] += tx
            bucket[2] += rx
            bucket[3] += int(failed)

    def leave(self, tx, rx, failed):
        self.transfer(tx, rx, failed, final=True)

    def beat(self, ms, peer=None):
        with self.lock:
            now = self.clock()
            self.beats.append((now, ms))
            if ms is not None:
                self.last = now
            if peer:
                self.peer = peer

    def snapshot(self, interval=60, history=False):
        with self.lock:
            now = self.clock()
            age = now - self.started
            buckets = [tuple(b) for b in self.buckets if b[0] >= int(now) - max(interval, 5)]
            samples = [(t, ms) for t, ms in self.beats if t >= now - interval]
            values = [ms for _, ms in samples if ms is not None]
            result = dict(sent=self.tx, received=self.rx, requests=self.requests, failures=self.failed,
                          active=self.active, seconds=int(age), peer=self.peer,
                          last_s=None if self.last is None else int(now - self.last))
        window = [b for b in buckets if b[0] > int(now) - 5]
        seconds = min(age, 4 + now % 1)
        result.update(up=round(sum(b[1] for b in window) / seconds) if seconds > 0 else None,
                      down=round(sum(b[2] for b in window) / seconds) if seconds > 0 else None,
                      rtt=samples[-1][1] if samples else None,
                      mean=round(sum(values) / len(values), 1) if values else None,
                      p95=sorted(values)[math.ceil(len(values) * .95)-1] if values else None,
                      jitter=round(sum(abs(a-b) for a, b in zip(values, values[1:])) /
                                   (len(values)-1), 1) if len(values) > 1 else None,
                      loss=round(100*(1-len(values)/len(samples)), 2) if samples else None)
        if history:
            result["traffic"] = [(int(now)-t, tx, rx, errors) for t, tx, rx, errors in buckets]
            result["latency"] = [(now-t, ms) for t, ms in samples]
        return result
