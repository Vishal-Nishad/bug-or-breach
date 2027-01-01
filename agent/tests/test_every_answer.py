from app.every_answer import accepted
from test_diagnosis import FAILING, GOOD, comparison, dependencies

ROLLBACK = {"root_cause": "bad_release", "component": "booking-v2", "action": "rollback"}


def test_only_answers_that_the_evidence_shows_are_accepted():
    found = accepted([comparison(GOOD, FAILING)])
    assert ROLLBACK in found and {a["root_cause"] for a in found} == {"bad_release"}
    assert accepted([comparison(GOOD, GOOD)]) == [{"root_cause": "no_fault", "component": "none", "action": "none"}]


def test_all_measurements_count_as_evidence():
    found = accepted([comparison(FAILING, FAILING), dependencies(postgres=False)])
    assert {(a["root_cause"], a["component"]) for a in found} == {("dependency", "postgres")}
