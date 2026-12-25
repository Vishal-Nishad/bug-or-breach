"""The runbooks: one Markdown file for each known problem, split into the parts that a search can find."""
import re
from dataclasses import dataclass
from pathlib import Path

# Every runbook has the same parts, so a reader in a hurry knows where to look
HEADINGS = ["Signs", "Confirm", "Easy to confuse with", "Repair", "After the repair"]


@dataclass(frozen=True)
class Section:
    source: str  # such as "redis.md#confirm". On GitHub, this is also the link to it
    title: str   # of the whole runbook
    heading: str
    text: str

    def in_context(self) -> str:
        """The text that is searched. Alone, a part such as "Repair" often does not say what it repairs."""
        return f"{self.title}\n{self.heading}\n{self.text}"


def words(text: str) -> str:
    """For the search by words. Postgres takes `kombu.exceptions.OperationalError` or `infra/nginx/nginx.conf` as one
    long word, and nobody searches for all of it. With spaces, each part of the name can be found."""
    return re.sub(r"[./](?=[A-Za-z_])", " ", text)


def read(folder: Path) -> list[Section]:
    """Read all runbooks. A file that does not fit stops everything, so that nothing is left out without a word."""
    sections = []
    for path in sorted(folder.glob("*.md")):
        if path.name != "README.md":
            sections += _split(path.name, path.read_text(encoding="utf-8"))
    if not sections:
        raise ValueError(f"There are no runbooks in {folder}")
    return sections


def _split(name: str, text: str) -> list[Section]:
    start, *parts = re.split(r"^## +", text, flags=re.MULTILINE)
    title = re.match(r"# +(.+)", start)
    headings = [part.split("\n", 1)[0].strip() for part in parts]
    if not title or headings != HEADINGS:
        raise ValueError(f"{name} needs a title and exactly these parts: {', '.join(HEADINGS)}")
    sections = [Section(f"{name}#{heading.lower().replace(' ', '-')}", title[1].strip(), heading,
                        part.split("\n", 1)[1].strip()) for heading, part in zip(headings, parts)]
    if empty := [s.source for s in sections if not s.text]:
        raise ValueError(f"{empty[0]} is empty")
    return sections
