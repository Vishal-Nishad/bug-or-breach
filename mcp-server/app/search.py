"""Searches the runbooks by words and by meaning at the same time, and joins both results.

Words find exact names, such as `kombu` or `max_connections`. Meaning finds "the mails are late" in a text that says
"emails do not arrive". The points of the two cannot be compared, so only the places count: a part that is high in
both lists wins. This is called reciprocal rank fusion.
"""
from dataclasses import dataclass

import psycopg
from psycopg.rows import class_row

from app import runbooks, tracing
from app.embedding import Embedder
from app.sources import SourceDown

RESULTS = 3

# BM25 for the words: a rare word counts more than a common one, and a hit in a short text more than in a long one.
# The search of Postgres (ts_rank) does not know which words are rare.
SEARCH = """
WITH by_meaning AS (
    SELECT source, 1 - (meaning <=> %(meaning)s::vector) AS similarity,
           row_number() OVER (ORDER BY meaning <=> %(meaning)s::vector, source) AS place
    FROM sections
), hits AS (
    SELECT source, cardinality(word.positions) AS times, length, avg_length,
           ln(1 + (total - count(*) OVER (PARTITION BY lexeme) + 0.5) / (count(*) OVER (PARTITION BY lexeme) + 0.5)) AS rarity
    FROM sections
    CROSS JOIN (SELECT count(*) AS total, avg(length) AS avg_length FROM sections) AS everything
    CROSS JOIN LATERAL unnest(words) AS word
    WHERE lexeme = ANY (tsvector_to_array(to_tsvector('english', %(question)s)))
), by_words AS (
    SELECT source, row_number() OVER (
        ORDER BY sum(rarity * times * 2.2 / (times + 1.2 * (0.25 + 0.75 * length / avg_length))) DESC, source) AS place
    FROM hits GROUP BY source
)
SELECT source, title, heading, body AS text, similarity
FROM sections JOIN by_meaning USING (source) LEFT JOIN by_words USING (source)
ORDER BY %(meaning_counts)s / (60.0 + by_meaning.place) + %(words_count)s * coalesce(1 / (60.0 + by_words.place), 0) DESC, source
LIMIT %(results)s
"""


@dataclass(frozen=True)
class Found:
    source: str
    title: str
    heading: str
    text: str
    similarity: float


class Runbooks:
    def __init__(self, url: str, embedder: Embedder):
        self._url, self._embedder = url, embedder

    def search(self, question: str, results: int = RESULTS, words: float = 1, meaning: float = 1) -> list[Found]:
        """The best parts first. There is always a nearest part, also for a question that no runbook answers. The last
        two arguments are for `measure_search`, which compares the two ways to search."""
        with tracing.retrieval(results) as span:
            numbers = str(self._embedder.question(question))
            try:
                with tracing.ask("postgresql", self._url), psycopg.connect(self._url, connect_timeout=3) as db:
                    if db.execute("SELECT model FROM built").fetchone() != (self._embedder.name,):
                        raise SourceDown("The runbook search", "its index was made with another model")
                    found = db.cursor(row_factory=class_row(Found)).execute(SEARCH, {
                        "question": runbooks.words(question), "meaning": numbers, "results": results,
                        "words_count": words, "meaning_counts": meaning}).fetchall()
            except psycopg.Error as e:
                raise SourceDown("The runbook search", type(e).__name__) from e
            span.set_attribute("bug_or_breach.runbooks.found", [f.source for f in found])
            # Many searches with a low number here mean that a runbook is missing
            span.set_attribute("bug_or_breach.runbooks.similarity", max(f.similarity for f in found))
            return found
