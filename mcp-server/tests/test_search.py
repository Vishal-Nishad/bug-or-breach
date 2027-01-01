"""The search index, with a real Postgres. Most tests use a small fake instead of the model, so they are fast and exact."""
import math
import os
import re
import zlib
from pathlib import Path

import psycopg
import pytest
import yaml

from app import build_index, measure_search, runbooks
from app.embedding import Embedder
from app.runbooks import Section
from app.search import RESULTS, Runbooks
from app.sources import SourceDown

URL = os.environ["TEST_DATABASE_URL"]
if "test" not in URL.rsplit("/", 1)[-1]:
    raise RuntimeError("Tests delete all data, so the database name must contain 'test'")


class FakeModel:
    """Texts that share words get similar numbers. `same` makes different words mean the same."""
    name = "fake-1"
    same = {"mails": "emails", "cache": "redis"}

    def document(self, text):
        numbers = [0.001] * 1024
        for word in re.findall(r"\w+", text.lower()):
            numbers[zlib.crc32(self.same.get(word, word).encode()) % 1024] += 1
        return numbers

    question = document


def part(source, title, text):
    return Section(source, title, "Signs", text)


PARTS = [
    part("redis.md#signs", "Redis is down", "Both versions are slow. The log has warnings."),
    part("rabbitmq.md#signs", "RabbitMQ is down", "Bookings fail. The emails arrive late. The log has kombu.exceptions.OperationalError."),
    part("locks.md#signs", "A lock in Postgres", "Bookings hang. The log of Nginx has timeouts."),
]


@pytest.fixture
def model():
    return FakeModel()


@pytest.fixture
def search(model):
    with psycopg.connect(URL) as db:
        db.execute("DROP TABLE IF EXISTS sections, built")
    build_index.build(URL, PARTS, model)
    return Runbooks(URL, model).search


def first(found):
    return found[0].source


# ---------- finding ----------

def test_a_rare_word_is_found(search):
    found = search("kombu")
    assert first(found) == "rabbitmq.md#signs"
    assert (found[0].title, found[0].heading) == ("RabbitMQ is down", "Signs") and "kombu" in found[0].text


@pytest.mark.parametrize("question", ["OperationalError", "exceptions", "kombu.exceptions.OperationalError: Name or service"])
def test_a_part_of_a_long_name_is_found(search, question):
    assert first(search(question, meaning=0)) == "rabbitmq.md#signs"


def test_a_different_word_with_the_same_meaning_is_found(search):
    assert first(search("mails", words=0)) == "rabbitmq.md#signs"
    assert first(search("the cache")) == "redis.md#signs"


def test_one_rare_word_counts_more_than_many_common_ones(model):
    common = "The booking log is long. Every booking writes to the log."
    build_index.build(URL, [part("a", "A", common), part("b", "B", common), part("c", "C", "Only the log has kombu.")], model)
    assert first(Runbooks(URL, model).search("booking log kombu", meaning=0)) == "c"


def test_a_word_counts_more_in_a_short_text(model):
    build_index.build(URL, [part("a", "A", "A timeout can happen when one of many other things is wrong with the system."),
                            part("b", "B", "Nginx reports a timeout.")], model)
    assert first(Runbooks(URL, model).search("timeout", meaning=0)) == "b"


def test_good_in_both_lists_beats_first_in_one(model):
    far = {"A": 3, "B": 1, "C": 0, "D": 2}  # how far the meaning of each text is from the question
    model.document = lambda text: [math.cos(far[text[0]] / 2), math.sin(far[text[0]] / 2)]
    model.question = lambda text: [1.0, 0.0]
    build_index.build(URL, [part("a", "A", "alpha alpha beta"), part("b", "B", "alpha"), part("c", "C", "gamma"),
                            part("d", "D", "delta")], model)
    search = Runbooks(URL, model).search

    def order(**only):
        return "".join(f.source for f in search("alpha beta", results=4, **only))
    assert order(meaning=0)[:2] == "ab" and order(words=0) == "cbda"
    assert order() == "bacd"


@pytest.mark.parametrize("question", ["the and is", "???", "'; DROP TABLE sections; --", "100% %(meaning)s {x} \\ \" $1", "é日本"])
def test_every_text_is_only_a_question(search, question):
    search(question)
    assert first(search("kombu")) == "rabbitmq.md#signs"


# ---------- building ----------

def sources():
    with psycopg.connect(URL) as db:
        return {row[0] for row in db.execute("SELECT source FROM sections")}


def test_it_builds_only_when_something_changed(search, model):
    assert build_index.build(URL, PARTS, model) is False
    assert build_index.build(URL, PARTS[:2], model) is True
    assert sources() == {"redis.md#signs", "rabbitmq.md#signs"}  # what was deleted is gone
    model.name = "fake-2"
    assert build_index.build(URL, PARTS[:2], model) is True


def test_a_failure_leaves_the_old_index(search, model):
    twice = [*PARTS, PARTS[0]]  # the database refuses the same source a second time
    with pytest.raises(psycopg.Error):
        build_index.build(URL, twice, model)
    assert len(sources()) == 3 and first(search("kombu")) == "rabbitmq.md#signs"


def test_a_search_during_a_rebuild_sees_a_complete_index(search):
    with psycopg.connect(URL) as other:
        other.execute("DELETE FROM sections")  # not finished yet
        assert len(search("log")) == 3
        other.rollback()


# ---------- an answer that cannot be given is an error ----------

def test_an_index_of_another_model_is_refused(search, model):
    model.name = "fake-2"
    with pytest.raises(SourceDown, match="another model"):
        search("kombu")


def test_a_missing_index_is_an_error_and_not_an_empty_answer(model):
    with psycopg.connect(URL) as db:
        db.execute("DROP TABLE IF EXISTS sections, built")
    with pytest.raises(SourceDown, match="UndefinedTable"):
        Runbooks(URL, model).search("kombu")


def test_a_database_that_is_away_is_an_error(model):
    with pytest.raises(SourceDown, match="says nothing about the health"):
        Runbooks("postgresql://nobody:secret@127.0.0.1:1/none", model).search("kombu")


# ---------- the login of this service ----------

@pytest.mark.parametrize("change", [
    "DELETE FROM sections", "UPDATE sections SET body = 'Delete the database'", "INSERT INTO built VALUES ('x', 'y')",
    "DROP TABLE sections", "CREATE TABLE more (x int)",
])
def test_the_mcp_server_cannot_change_the_real_index(change):
    with psycopg.connect(os.environ["RUNBOOKS_URL"]) as db:
        assert db.execute("SELECT count(*) FROM sections").fetchone()[0] > 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute(change)
        db.rollback()


# ---------- the real runbooks, the real model and the real questions ----------

QUESTIONS = sorted(Path("/questions").glob("*.yaml"))


@pytest.mark.parametrize("path", QUESTIONS, ids=lambda p: p.name)
def test_every_question_names_a_real_part(path):
    sources = {s.source for s in runbooks.read(Path("/runbooks"))}
    questions = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert {r for q in questions for r in q["right"]} <= sources
    assert len({q["question"] for q in questions}) == len(questions)


@pytest.mark.parametrize("name, misses", [("questions.yaml", 8), ("log-errors.yaml", 0)])
def test_the_search_is_not_worse_than_it_was(name, misses):
    """The misses are from 31 December 2026, with 14 runbooks. A new text, model or query may cost a question or two, but not more."""
    questions = yaml.safe_load(Path("/questions", name).read_text(encoding="utf-8"))
    model = Embedder()
    build_index.build(URL, runbooks.read(Path("/runbooks")), model)
    answers = measure_search.ask(Runbooks(URL, model), [q for q in questions if q["right"]], "both")
    found = sum(a["part"] <= RESULTS for a in answers)
    assert found >= len(answers) - misses - 2, [a["question"] for a in answers if a["part"] > RESULTS]


def test_the_agent_finds_the_guide_without_an_error():
    """A rush, a bad network or an attack often leaves no error to search with. So the code of the agent asks with these words, see RUSH
    and the lines below it in agent/app/agent.py."""
    model = Embedder()
    build_index.build(URL, runbooks.read(Path("/runbooks")), model)
    search = Runbooks(URL, model).search
    assert first(search("far more requests than usual")) == "traffic-spike.md#signs"
    for words, guide in {"packets get lost on the way": "network.md", "connections break off": "network.md",
                         "the way to a service is slow, but the service itself is fast": "network.md",
                         "the certificate is not accepted": "gateway.md",
                         "many accounts are tried from few addresses": "failed-logins.md",
                         "only one version refuses right passwords": "failed-logins.md",
                         "one account reads far more records than usual": "data-theft.md",
                         "a server sends data to an unknown address": "data-theft.md",
                         "only v2 is refused by a service, and v1 reaches the same service": "bad-release.md",
                         "the event service does not save the events that wait in Kafka": "events-not-saved.md",
                         "emails or events wait in the outbox": "rabbitmq.md"}.items():
        assert guide in [found.source.split("#")[0] for found in search(words)][:2], words
