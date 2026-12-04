"""Offline accuracy measurement for the task classifier.

Three labelled sets, all invented:
- the 300 Step 11 benchmark tasks (well-formed, one per category family);
- ``classifier_eval.json``: everyday-style messages the rules were TUNED on, so
  accuracy there is optimistic;
- ``classifier_heldout.json``: messages written after tuning and never tuned
  against. This is the honest estimate for real use.

No model is called. Reports overall/per-task accuracy and the most common
confusions; only labels and counts are returned, never message text.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from backend.broker.classifier import classify_task
from backend.contracts import TaskCategory
from backend.privacy.analyzer import DetectionSpan
from backend.privacy.sanitizer import Sanitizer

ROOT = Path(__file__).resolve().parents[2]
DATASETS = ROOT / "evaluation" / "datasets"


class _NoDetections:
    version = "classifier-eval-no-detections-v1"

    def analyze(self, text: str) -> tuple[DetectionSpan, ...]:
        return ()


@dataclass
class EvalReport:
    name: str
    total: int = 0
    correct: int = 0
    per_task: dict[str, list[int]] = field(default_factory=dict)  # task -> [correct, total]
    confusions: Counter[tuple[str, str]] = field(default_factory=Counter)

    @property
    def accuracy(self) -> float:
        return self.correct / self.total if self.total else 0.0

    def summary(self) -> str:
        lines = [f"{self.name}: {self.correct}/{self.total} = {self.accuracy:.1%}"]
        for task in TaskCategory:
            ok, n = self.per_task.get(task.value, [0, 0])
            if n:
                lines.append(f"  {task.value:<10} {ok:>3}/{n:<3} {ok / n:.0%}")
        if self.confusions:
            lines.append("  most common mix-ups (expected -> got):")
            for (want, got), count in self.confusions.most_common(6):
                lines.append(f"    {want} -> {got}: {count}")
        return "\n".join(lines)


def _score(name: str, cases: list[tuple[str, str]]) -> EvalReport:
    sanitizer = Sanitizer(_NoDetections())
    report = EvalReport(name)
    for text, expected in cases:
        got = classify_task(sanitizer.sanitize(uuid4(), text).payload).task.value
        bucket = report.per_task.setdefault(expected, [0, 0])
        bucket[1] += 1
        report.total += 1
        if got == expected:
            bucket[0] += 1
            report.correct += 1
        else:
            report.confusions[(expected, got)] += 1
    return report


def benchmark_cases() -> list[tuple[str, str]]:
    cases: list[tuple[str, str]] = []
    for split in ("dev_train", "dev_validation"):
        document = json.loads((DATASETS / f"{split}.json").read_text(encoding="utf-8"))
        cases.extend((task["prompt"], task["category"]) for task in document["tasks"])
    return cases


def handwritten_cases() -> list[tuple[str, str]]:
    document = json.loads((DATASETS / "classifier_eval.json").read_text(encoding="utf-8"))
    return [(case["text"], case["task"]) for case in document["cases"]]


def heldout_cases() -> list[tuple[str, str]]:
    document = json.loads((DATASETS / "classifier_heldout.json").read_text(encoding="utf-8"))
    return [(case["text"], case["task"]) for case in document["cases"]]


def evaluate() -> tuple[EvalReport, EvalReport, EvalReport]:
    return (
        _score("benchmark tasks", benchmark_cases()),
        _score("tuning set (optimistic)", handwritten_cases()),
        _score("held-out (honest estimate)", heldout_cases()),
    )
