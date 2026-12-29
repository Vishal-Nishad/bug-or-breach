"""Does the judge see what a careful reader sees?

    python evals/check_judge.py

judge-labels.json has claims from the evaluation with a verdict that was written before the judge's verdict was looked at.
This compares the two and shows every difference. The claims of the large model helped to improve the question to the judge.
The claims of the small model were kept for the test, so only their numbers say how good the judge is.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def compare(labels: list[dict], results: list[dict]) -> tuple[list[tuple[dict, dict]], list[dict]]:
    """Give (label, claim with the judge's verdict) for each label, and the labels whose claim is not there any more."""
    judged = {(r["incident"], r["system"], r["model"], c["claim"]): c for r in results for c in r.get("claims") or []}
    key = lambda label: (label["incident"], label["system"], label["model"], label["claim"])
    return [(l, judged[key(l)]) for l in labels if key(l) in judged], [l for l in labels if key(l) not in judged]


def main() -> None:
    read = lambda name: json.loads((HERE / name).read_text(encoding="utf-8"))
    pairs, missing = compare(read("judge-labels.json"), read("results.json"))
    for model in sorted({label["model"] for label, _ in pairs}):
        for wanted in (True, False):
            same = [judge for label, judge in pairs if label["model"] == model and label["supported"] is wanted]
            print(f"{model}, {'supported' if wanted else 'not supported'}: the judge agrees with "
                  f"{sum(judge['supported'] is wanted for judge in same)} of {len(same)}")
    for label, judge in pairs:
        if label["supported"] is not judge["supported"]:
            print(f"\n{label['incident']} {label['system']} {label['model']}: {label['claim']}\n  reader: {label['why']}"
                  f"\n  judge:  {judge.get('reason')}")
    if missing:
        print(f"\n{len(missing)} labels belong to claims that are not in results.json any more")


if __name__ == "__main__":
    main()
