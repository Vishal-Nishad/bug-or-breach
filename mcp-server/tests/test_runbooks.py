"""The runbooks are read completely or not at all, and the real ones keep the rules of this project."""
import re
from pathlib import Path

import pytest

from app import runbooks
from app.embedding import Embedder

REAL = Path("/runbooks")
GOOD = "# Redis is down\n\nWhat it is.\n\n" + "".join(f"## {h}\n\nText about {h}.\n\n" for h in runbooks.HEADINGS)


def folder(tmp_path, **files):
    for name, text in files.items():
        (tmp_path / f"{name}.md").write_text(text, encoding="utf-8")
    return tmp_path


def test_a_runbook_is_split_into_its_parts(tmp_path):
    parts = runbooks.read(folder(tmp_path, redis=GOOD, README="# Not a runbook"))
    assert [p.source for p in parts] == ["redis.md#signs", "redis.md#confirm", "redis.md#easy-to-confuse-with",
                                         "redis.md#repair", "redis.md#after-the-repair"]
    assert parts[3].text == "Text about Repair."
    assert parts[3].in_context() == "Redis is down\nRepair\nText about Repair."


@pytest.mark.parametrize("change", [
    lambda t: t.replace("# Redis is down\n", ""),
    lambda t: t.replace("## Repair", "## Fix"),
    lambda t: t.replace("## Repair", "### Repair"),
    lambda t: t + "## One more\n\nText",
    lambda t: t.replace("Text about Repair.", ""),
])
def test_a_file_that_does_not_fit_stops_everything(tmp_path, change):
    with pytest.raises(ValueError, match="broken.md"):
        runbooks.read(folder(tmp_path, broken=change(GOOD), redis=GOOD))


def test_an_empty_folder_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="no runbooks"):
        runbooks.read(tmp_path)


# ---------- the real runbooks ----------

def test_the_model_can_read_every_part_to_its_end():
    model = Embedder()
    for part in runbooks.read(REAL):
        model.document(part.in_context())  # raises an error for a part that is too long


def test_the_runbooks_do_not_know_how_the_faults_are_made():
    """The agent reads them. With the names of the prepared faults, a test of the agent would prove nothing."""
    for path in REAL.glob("*.md"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"break\.py|chaos|slow-v2|v2-errors|redis-down|_dev_", text), path.name


def test_links_between_the_runbooks_work():
    sources = {p.source for p in runbooks.read(REAL)}
    names = {s.split("#")[0] for s in sources}
    for path in REAL.glob("*.md"):
        # Links to other folders start with ../ and those folders are not in this image
        for target in re.findall(r"\]\((?!\.\./)([^)]+)\)", path.read_text(encoding="utf-8")):
            assert target in sources | names, f"{path.name} links to {target}"
