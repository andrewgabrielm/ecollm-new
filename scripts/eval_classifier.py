"""Measure task-classifier accuracy offline (no model calls). Prints counts only."""

from backend.broker.classifier_eval import evaluate


def main() -> int:
    for report in evaluate():
        print(report.summary())
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
