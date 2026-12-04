"""Accuracy floor for the task classifier on invented, labelled messages.

Thresholds sit just under measured values (2026-12-02: benchmark 100%, tuning
100%, held-out 75.8%) so a rule change that quietly degrades routing fails here.
The held-out figure is the honest one; never tune rules against that file.
"""

from backend.broker.classifier_eval import evaluate


def test_classifier_accuracy_does_not_regress() -> None:
    benchmark, tuning, heldout = evaluate()
    assert benchmark.total == 300 and benchmark.accuracy >= 0.97, benchmark.summary()
    assert tuning.accuracy >= 0.95, tuning.summary()
    assert heldout.total >= 30 and heldout.accuracy >= 0.70, heldout.summary()
