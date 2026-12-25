"""Builds the search index of the runbooks: `python -m app.build_index`.

It is a job of its own that runs once at every start, because it is the only part that may write to the index.
The MCP server can only read. The index is made new from the files, so there is nothing to migrate or to back up.
"""
import hashlib
import os
import sys
from pathlib import Path

import psycopg

from app import runbooks
from app.embedding import Embedder

TABLES = """
DROP TABLE IF EXISTS sections, built;
CREATE TABLE sections (
    source text PRIMARY KEY,
    title text NOT NULL,
    heading text NOT NULL,
    body text NOT NULL,
    words tsvector NOT NULL,  -- for the search by words
    length int NOT NULL,      -- how many words that are
    meaning vector NOT NULL   -- for the search by meaning
);
-- What the index was made from. The MCP server needs the same model for the question
CREATE TABLE built (model text NOT NULL, input text NOT NULL, at timestamptz NOT NULL DEFAULT now());
"""
ADD = """
INSERT INTO sections
SELECT source, title, heading, body, words, (SELECT coalesce(sum(cardinality(positions)), 0) FROM unnest(words)), meaning
FROM (VALUES (%s, %s, %s, %s, to_tsvector('english', %s), %s::vector))
    AS new (source, title, heading, body, words, meaning)
"""


def build(url: str, sections: list[runbooks.Section], embedder: Embedder) -> bool:
    """Give False if the index is already made from exactly this."""
    texts = [(s.source, s.title, s.heading, s.text, runbooks.words(s.in_context())) for s in sections]
    made_from = hashlib.sha256(repr((TABLES, ADD, embedder.name, texts)).encode()).hexdigest()
    with psycopg.connect(url) as db:
        if db.execute("SELECT to_regclass('built')").fetchone()[0] and \
                db.execute("SELECT 1 FROM built WHERE input = %s", (made_from,)).fetchone():
            return False
    meanings = [str(embedder.document(s.in_context())) for s in sections]
    # The slow part is over. All changes are one transaction, so a search sees the old index or the new one, never half
    with psycopg.connect(url) as db:
        db.execute(TABLES)
        with db.cursor() as cursor:
            cursor.executemany(ADD, [(*text, meaning) for text, meaning in zip(texts, meanings)])
        db.execute("INSERT INTO built (model, input) VALUES (%s, %s)", (embedder.name, made_from))
    return True


if __name__ == "__main__":
    found = runbooks.read(Path(sys.argv[1] if len(sys.argv) > 1 else "/runbooks"))
    new = build(os.environ["RUNBOOKS_OWNER_URL"], found, Embedder())
    print(f"{len(found)} parts of {len({s.title for s in found})} runbooks:", "index built" if new else "nothing changed")
