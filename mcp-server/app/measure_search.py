"""How good is the search? Asks every question of a file and compares the result with the right parts.

    python -m app.measure_search questions.yaml            the numbers
    python -m app.measure_search questions.yaml --misses   also every question that went wrong

It measures the search alone, without the agent. If the right part is not found, no prompt can repair that.
"""
import argparse
import os
import time
from pathlib import Path
from statistics import median

import yaml

from app.embedding import Embedder
from app.search import RESULTS, Runbooks

METHODS = {"words": (1, 0), "meaning": (0, 1), "both": (1, 1)}


def ask(runbooks: Runbooks, questions: list[dict], method: str) -> list[dict]:
    """For each question: at which place is the first right part, and the first part of the right runbook?"""
    words, meaning = METHODS[method]
    answers = []
    for q in questions:
        start = time.perf_counter()
        found = runbooks.search(q["question"], results=1000, words=words, meaning=meaning)
        seconds = time.perf_counter() - start
        sources = [f.source for f in found]
        books = {r.split("#")[0] for r in q["right"]}
        answers.append({
            **q, "seconds": seconds, "got": sources[:RESULTS], "similarity": max(f.similarity for f in found),
            "part": next((i for i, s in enumerate(sources, 1) if s in q["right"]), None),
            "book": next((i for i, s in enumerate(sources, 1) if s.split("#")[0] in books), None),
        })
    return answers


def summary(answers: list[dict]) -> dict:
    """Counts and not percentages, because there are few questions."""
    covered = [a for a in answers if a["right"]]

    def within(key: str, k: int) -> str:
        return f"{sum(a[key] <= k for a in covered)} of {len(covered)}"
    return {"right part first": within("part", 1), f"right part in the first {RESULTS}": within("part", RESULTS),
            f"right runbook in the first {RESULTS}": within("book", RESULTS)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("questions", type=Path)
    parser.add_argument("--misses", action="store_true")
    args = parser.parse_args()
    questions = yaml.safe_load(args.questions.read_text(encoding="utf-8"))
    runbooks = Runbooks(os.environ["RUNBOOKS_URL"], Embedder())
    runbooks.search("the first search also loads things")

    results = {method: ask(runbooks, questions, method) for method in METHODS}
    lines = {method: summary(answers) for method, answers in results.items()}
    print("| Search by |", " | ".join(lines["both"]), "|")
    print("|---" * (len(lines["both"]) + 1) + "|")
    for method, line in lines.items():
        print(f"| {method} |", " | ".join(line.values()), "|")
    both = results["both"]
    kinds = {kind: summary([a for a in both if a["kind"] == kind]) for kind in dict.fromkeys(a["kind"] for a in both if a["right"])}
    part = f"right part in the first {RESULTS}"
    print(f"\n{part.capitalize()}, by kind of question:", ", ".join(f"{kind} {s[part]}" for kind, s in kinds.items()))
    print(f"One search takes {1000 * median(a['seconds'] for a in both):.0f} ms (median).")
    if no_answer := [a["similarity"] for a in both if not a["right"]]:
        # Could the search itself say "no runbook covers this"? Only if these two did not overlap
        print(f"The nearest part has a similarity from {min(a['similarity'] for a in both if a['right']):.2f} for "
              f"questions with an answer, and up to {max(no_answer):.2f} for the {len(no_answer)} without one.")
    if args.misses:
        for a in both:
            if a["right"] and a["part"] > RESULTS:
                print(f"- {a['question']}\n  wanted {a['right']} (place {a['part']}), got {a['got']}")


if __name__ == "__main__":
    main()
