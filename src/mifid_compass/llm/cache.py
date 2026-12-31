"""Persistent cache and pacing for LLM calls (generation benchmark, ADR 0011).

Free tiers have per-minute and per-day limits, so a benchmark run must be resumable:

- `CachedLLM` wraps any `LLM`. Each completion is stored under
  ``sha256(name, system, prompt, json_mode)``, appended as one JSON line to `path` and
  flushed at once: a run interrupted by a quota error loses nothing, and the next run only
  calls the provider for the prompts it has not seen. Calls are deterministic
  (temperature 0), so a cached answer is the answer the provider would give again.
- Truncated completions (``finish_reason == "length"``) are not cached: they are an error
  the caller fixes by raising the output budget.
- ``min_interval_s`` spaces the real (uncached) calls, to stay under per-minute limits
  instead of relying on 429 retries.
"""

import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path

from mifid_compass.llm import LLM, Completion, _text_of


def cache_key(name: str, prompt: str, system: str | None, json_mode: bool) -> str:
    payload = json.dumps([name, system or "", prompt, json_mode], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class CachedLLM:
    def __init__(
        self,
        llm: LLM,
        path: Path,
        min_interval_s: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.llm = llm
        self.name = llm.name
        self.path = path
        self.min_interval_s = min_interval_s
        self._clock = clock
        self._sleep = sleep
        self._last_call: float | None = None
        self.hits = 0
        self.misses = 0
        self._entries: dict[str, Completion] = {}
        if path.exists():
            with path.open(encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        row = json.loads(line)
                        self._entries[row["key"]] = Completion(row["text"], row["finish_reason"])

    def __len__(self) -> int:
        return len(self._entries)

    def _wait(self) -> None:
        if self._last_call is not None and self.min_interval_s > 0:
            remaining = self.min_interval_s - (self._clock() - self._last_call)
            if remaining > 0:
                self._sleep(remaining)
        self._last_call = self._clock()

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        key = cache_key(self.name, prompt, system, json_mode)
        cached = self._entries.get(key)
        if cached is not None:
            self.hits += 1
            return cached
        self.misses += 1
        self._wait()
        completion = self.llm.chat(prompt, system=system, json_mode=json_mode)
        if not completion.truncated:
            self._entries[key] = completion
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                row = {"key": key, "model": self.name, "text": completion.text,
                       "finish_reason": completion.finish_reason}  # fmt: skip
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return completion

    def complete(self, prompt: str, system: str | None = None) -> str:
        return _text_of(self.name, self.chat(prompt, system))
