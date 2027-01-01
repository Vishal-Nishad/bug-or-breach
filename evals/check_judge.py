"""Does the judge see what a careful reader sees?

    python evals/check_judge.py

judge-labels.json has claims from the evaluation of 29 December with a verdict that was written before the judge's verdict was
looked at. Later evaluations have other claims, so the verdict of the judge is saved there too.
This compares the two and shows every difference. The claims of the large model helped to improve the question to the judge.
The claims of the small model were kept for the test, so only their numbers say how good the judge is.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def compare(labels: list[dict], results: list[dict]) -> tuple[list[tuple[dict, dict]], list[dict]]:
    """Give (label, claim with the judge's verdict) for each label, and the labels without any verdict of the judge."""
    judged = {(r["incident"], r["system"], r["model"], c["claim"]): c for r in results for c in r.get("claims") or []}
    key = lambda label: (label["incident"], label["system"], label["model"], label["claim"])
    verdict = lambda label: judged.get(key(label)) or label.get("judge")
    return [(l, verdict(l)) for l in labels if verdict(l)], [l for l in labels if not verdict(l)]


def main() -> None:
    sys.stdout.reconfigure(errors="replace")  # models write special hyphens, and the console of Windows does not know them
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
        print(f"\n{len(missing)} labels have no verdict of the judge")


if __name__ == "__main__":
    main()
