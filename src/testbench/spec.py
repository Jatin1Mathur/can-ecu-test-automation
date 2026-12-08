"""YAML test specifications: loading, validation and execution.

A spec file holds a list of test cases. Each case names the requirements it
verifies, the initial stimuli (setup) and a list of steps. Test engineers add
or change tests in YAML only - no Python changes needed.

Step types
  set:            {Message: {Signal: value, ...}}       change cyclic stimuli
  stop:           Message                               stop sending (timeout test)
  start:          Message                               resume sending
  wait_ms:        200                                   just wait
  expect:         {Message.Signal: condition, ...}      all true within `within_ms`
  hold:           {Message.Signal: condition, ...}      true in every frame for `for_ms`
  expect_cycle:   {message, period_ms, tolerance_ms, samples}
  expect_counter: {signal: Message.Signal, modulo, samples}

Conditions
  80 / "ACTIVE"          equal (numbers compared with 1e-6 tolerance)
  {min: 0.1, max: 2.0}   range (either bound optional)
  {ne: 0}                not equal
  {gt: 0} / {lt: 0}      strictly greater / less
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .bench import TestBench

STEP_KEYS = {"set", "stop", "start", "wait_ms", "expect", "hold", "expect_cycle", "expect_counter"}
COND_KEYS = {"min", "max", "ne", "gt", "lt", "eq"}


class SpecError(ValueError):
    """The YAML file itself is wrong (not a test failure)."""


@dataclass
class TestSpec:
    __test__ = False

    id: str
    title: str
    requirements: list[str]
    steps: list[dict[str, Any]]
    setup: dict[str, dict[str, Any]] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    source: str = ""


# --------------------------------------------------------------------- loading
def _validate(case: dict[str, Any], source: str, known_reqs: set[str] | None) -> TestSpec:
    for key in ("id", "title", "requirements", "steps"):
        if key not in case:
            raise SpecError(f"{source}: test case without '{key}'")
    reqs = case["requirements"]
    if not reqs:
        raise SpecError(f"{source}:{case['id']}: every test must trace to at least one requirement")
    if known_reqs is not None:
        unknown = set(reqs) - known_reqs
        if unknown:
            raise SpecError(f"{source}:{case['id']}: unknown requirement(s) {sorted(unknown)}")
    for i, step in enumerate(case["steps"], 1):
        kinds = STEP_KEYS & set(step)
        if len(kinds) != 1:
            raise SpecError(f"{source}:{case['id']} step {i}: needs exactly one of {sorted(STEP_KEYS)}")
    return TestSpec(
        id=case["id"],
        title=case["title"],
        requirements=list(reqs),
        steps=case["steps"],
        setup=case.get("setup", {}),
        tags=case.get("tags", []),
        source=source,
    )


def load_requirements(path: Path | str) -> dict[str, dict[str, str]]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def load_specs(folder: Path | str, known_reqs: set[str] | None = None) -> list[TestSpec]:
    specs: list[TestSpec] = []
    for file in sorted(Path(folder).glob("*.yaml")):
        doc = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
        for case in doc.get("tests", []):
            specs.append(_validate(case, file.name, known_reqs))
    ids = [s.id for s in specs]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise SpecError(f"duplicate test ids: {sorted(duplicates)}")
    return specs


# ------------------------------------------------------------------ conditions
def check(actual: Any, condition: Any) -> bool:
    if isinstance(condition, dict):
        unknown = set(condition) - COND_KEYS
        if unknown:
            raise SpecError(f"unknown condition keys {sorted(unknown)}")
        ok = True
        if "eq" in condition:
            ok &= check(actual, condition["eq"])
        if "ne" in condition:
            ok &= not check(actual, condition["ne"])
        if "min" in condition:
            ok &= actual >= condition["min"] - 1e-6
        if "max" in condition:
            ok &= actual <= condition["max"] + 1e-6
        if "gt" in condition:
            ok &= actual > condition["gt"]
        if "lt" in condition:
            ok &= actual < condition["lt"]
        return bool(ok)
    if isinstance(condition, (int, float)) and isinstance(actual, (int, float)):
        return math.isclose(actual, condition, abs_tol=1e-6)
    return str(actual) == str(condition)


def _split(path: str) -> tuple[str, str]:
    message, _, signal = path.partition(".")
    if not signal:
        raise SpecError(f"expected 'Message.Signal', got {path!r}")
    return message, signal


def _group_by_message(conditions: dict[str, Any]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for path, cond in conditions.items():
        message, signal = _split(path)
        grouped.setdefault(message, {})[signal] = cond
    return grouped


class StepFailed(AssertionError):
    pass


# -------------------------------------------------------------------- execution
class SpecRunner:
    """Executes a TestSpec against a TestBench and records a readable step log."""

    DEFAULT_WITHIN_MS = 200

    def __init__(self, bench: TestBench, timing_scale: float = 1.0):
        self.bench = bench
        # HiL/CI machines can be slower; timing limits can be scaled from the CLI.
        self.timing_scale = timing_scale
        self.log: list[str] = []

    def _ms(self, value: float) -> float:
        return value * self.timing_scale / 1000.0

    def run(self, spec: TestSpec) -> None:
        for message, signals in spec.setup.items():
            self.bench.set_signals(message, **signals)
        for i, step in enumerate(spec.steps, 1):
            kind = (STEP_KEYS & set(step)).pop()
            self.log.append(f"step {i}: {kind} {step[kind]}")
            getattr(self, f"_step_{kind}")(step)

    # -- stimuli
    def _step_set(self, step: dict) -> None:
        for message, signals in step["set"].items():
            self.bench.set_signals(message, **signals)

    def _step_stop(self, step: dict) -> None:
        self.bench.stop_message(step["stop"])

    def _step_start(self, step: dict) -> None:
        self.bench.start_message(step["start"])

    def _step_wait_ms(self, step: dict) -> None:
        time.sleep(step["wait_ms"] / 1000.0)

    # -- checks
    def _step_expect(self, step: dict) -> None:
        within = step.get("within_ms", self.DEFAULT_WITHIN_MS)
        since = time.perf_counter()
        for message, conds in _group_by_message(step["expect"]).items():
            hit = self.bench.monitor.wait_for(
                message,
                lambda sig, c=conds: all(check(sig[k], v) for k, v in c.items()),
                timeout=self._ms(within),
                since=since,
            )
            if hit is None:
                last = self.bench.monitor.latest(message)
                seen = {k: last.signals.get(k) for k in conds} if last else "no frame received"
                raise StepFailed(f"{message}: expected {conds} within {within} ms, last seen {seen}")
            self.log.append(f"    ok after {(hit.t - since) * 1000:.1f} ms")

    def _step_hold(self, step: dict) -> None:
        duration = step["for_ms"] / 1000.0  # hold windows are not scaled: longer is stricter
        since = time.perf_counter()
        time.sleep(duration)
        for message, conds in _group_by_message(step["hold"]).items():
            frames = self.bench.monitor.samples(message, since)
            if not frames:
                raise StepFailed(f"{message}: no frames during {step['for_ms']} ms hold")
            for f in frames:
                for k, v in conds.items():
                    if not check(f.signals[k], v):
                        at = (f.t - since) * 1000
                        raise StepFailed(f"{message}.{k}={f.signals[k]!r} violates {v} at {at:.1f} ms of hold")
            self.log.append(f"    held over {len(frames)} frames")

    def _step_expect_cycle(self, step: dict) -> None:
        cfg = step["expect_cycle"]
        message, period, tol = cfg["message"], cfg["period_ms"], cfg.get("tolerance_ms", 5)
        n = cfg.get("samples", 50)
        since = time.perf_counter()
        time.sleep((n + 2) * period / 1000.0)
        frames = self.bench.monitor.samples(message, since)[: n + 1]
        if len(frames) < n + 1:
            raise StepFailed(f"{message}: only {len(frames)} frames, expected {n + 1}")
        gaps = [(b.t - a.t) * 1000 for a, b in zip(frames, frames[1:], strict=False)]
        mean = sum(gaps) / len(gaps)
        self.log.append(f"    mean period {mean:.2f} ms, min {min(gaps):.2f}, max {max(gaps):.2f}")
        if abs(mean - period) > tol:
            raise StepFailed(f"{message}: mean period {mean:.2f} ms, expected {period} +/- {tol} ms")
        max_gap = cfg.get("max_gap_ms")
        if max_gap is not None and max(gaps) > max_gap * self.timing_scale:
            raise StepFailed(f"{message}: largest gap {max(gaps):.2f} ms exceeds {max_gap} ms")

    def _step_expect_counter(self, step: dict) -> None:
        cfg = step["expect_counter"]
        message, signal = _split(cfg["signal"])
        modulo, n = cfg.get("modulo", 16), cfg.get("samples", 40)
        since = time.perf_counter()
        deadline = since + self._ms(n * 20 * 3)
        while len(self.bench.monitor.samples(message, since)) < n + 1 and time.perf_counter() < deadline:
            time.sleep(0.01)
        frames = self.bench.monitor.samples(message, since)[: n + 1]
        if len(frames) < n + 1:
            raise StepFailed(f"{message}: only {len(frames)} frames for counter check")
        for a, b in zip(frames, frames[1:], strict=False):
            expected = (a.signals[signal] + 1) % modulo
            if b.signals[signal] != expected:
                raise StepFailed(f"{signal}: {a.signals[signal]} -> {b.signals[signal]}, expected {expected}")
        self.log.append(f"    {n} consecutive increments ok")
