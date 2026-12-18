"""Share expensive read-only probes between local tabs."""
import threading
from time import monotonic


class Probe:
    def __init__(self, ttl):
        self.ttl = ttl
        self.lock = threading.Lock()
        self.generation = -1
        self.until = 0

    def read(self, collect):
        with self.lock:
            generation = _generation
            if generation != self.generation or monotonic() >= self.until:
                value = collect()
                self.value = value
                self.until = monotonic() + self.ttl
                self.generation = generation
            return self.value


_generation = 0
_guard = threading.Lock()
projects = Probe(1.5)
tools = Probe(5)
environment = Probe(10)
assets = Probe(5)


def invalidate():
    global _generation
    with _guard:
        _generation += 1
