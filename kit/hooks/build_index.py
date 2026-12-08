#!/usr/bin/env python3
"""Builds the index of the work folder: one line per document, grouped by project.

    sh .workspace-kit/hooks/run.sh .workspace-kit/hooks/build_index.py
    sh .workspace-kit/hooks/run.sh .workspace-kit/hooks/build_index.py --check

The index is what an agent reads first when it looks for something, so it has to
be short and it has to be true. It is built from the documents themselves and
never written by hand: the description comes from the `description` line in a
document's header, or from the first line of prose under its title.

With no option it writes `<work-folder>/index.md`. With `--check` it writes
nothing, lists what is wrong and exits 1 if anything is: an index that no longer
matches the folder, documents with no description, documents too large to be
read whole, and documents that still hold what a template or a chat left behind.
No model, standard library only.
"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kitlib  # noqa: E402

INDEX_NAME = "index.md"
LOG_NAME = "log.md"
LARGE = 40_000  # bytes. Past this a document is read in part or not at all.
MAX_DESCRIPTION = 200
HEADER_KEYS = ("description", "date", "status")
HEADER_LINE = re.compile(r"^(description|date|status)\s*:\s*(.*)$", re.I)
PLACEHOLDER = re.compile(r"^\[.*\]$")
# Documents every project has. Listed first, and never asked for a header.
FIXED = ("README.md", "context.md", "decisions.md")
# Every index this script writes says so. An index.md without it is someone's own, and is left alone.
MARK = "`.workspace-kit/hooks/build_index.py`"

# What a finished document should not still hold. Each is a mark a script can see
# without judging the prose: a template's blank that was never filled, a line
# written to the person in the chat, a date nobody filled in, and what a chatbot
# leaves behind in a link or in the text. Code is never looked at.
SQUARE = re.compile(r"(?<![!\[\]\\])\[([^\[\]]+)\](?![(\[])")
CODE_SPAN = re.compile(r"`[^`]*`")
LINK_LABEL = re.compile(r"^ {0,3}\[([^\[\]]+)\]:\s")
MARKERS = re.compile(r"^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)+")
LETTER = re.compile(r"[^\W\d_]")
BLANK_DATE = re.compile(r"\b(?:\d{4}|YYYY)-(?:\d{2}|XX|MM)-(?:XX|DD)\b")
CHAT_TAG = re.compile(r"[?&](utm_source=(?:openai|chatgpt\.com|copilot\.com)|referrer=grok\.com)", re.I)
CHAT_MARKUP = re.compile(r"oaicite|as an ai language model|as a large language model", re.I)
# How a chat reply opens and closes, in English and Norwegian. Checked only on the
# first and the last line of running text, where a pasted reply shows.
# \u00f8 is o with a stroke, \u00e5 is a with a ring.
OPENING = re.compile(
    r"^(?:(?:sure|certainly|of course|absolutely|great question|selvf\u00f8lgelig|klart)[,!.:]"
    r"|(?:here is|here's|here are|below is|her er|nedenfor er|nedenfor finner du|under finner du)\s)", re.I)
CLOSING = re.compile(
    r"let me know|hope this helps|would you like me to|do you want me to|feel free to ask"
    r"|is there anything else|si ifra|gi beskjed om du|vil du at jeg|\u00f8nsker du at jeg"
    r"|h\u00e5per dette hjelper", re.I)
MAX_QUOTE = 60
# What a transcript or a quotation puts in brackets on purpose: a sound, a gap,
# an editor's mark or who is speaking, alone or with a number or a time after it.
# These are not a template's blanks. \u00f8 is o with a stroke.
SPOKEN = re.compile(
    r"^(?:laughter|laughs|laughing|applause|inaudible|unintelligible|unclear|crosstalk|overlapping"
    r"|pause|silence|music|sighs|coughs|sic|redacted|speaker|interviewer|interviewee|respondent"
    r"|participant|moderator|latter|ler|applaus|uh\u00f8rlig|uklart|utydelig|stillhet|musikk"
    r"|sladdet|avbrutt|intervjuer|informant|deltaker|deltager)(?:[\W\d]+)?$", re.I)
# A project's context.md is a form that fills up as the project learns. A field
# in it that still reads as the template wrote it is a question nobody has
# answered yet, which is where the rules send what is not known. It is not
# reported. The template is looked for where setup puts it, then in the kit.
FORM = "context.md"
FORM_SOURCES = (("..", "templates", "project"), ("..", "template", "project"))


def is_ours(text: str) -> bool:
    return MARK in text


def read_header(lines: list[str]) -> tuple[dict, int]:
    """The header between two `---` lines at the top, and the line the body starts on."""
    if not lines or lines[0].strip() != "---":
        return {}, 0
    found: dict = {}
    for number, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return found, number + 1
        match = HEADER_LINE.match(line.strip())
        if match:
            value = match.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if value and not PLACEHOLDER.match(value):
                found[match.group(1).lower()] = value
    return {}, 0  # never closed: not a header


def outside_code(lines: list[str], start: int = 0):
    """Every line that is not code or empty, from `start` on, with its number in the file."""
    in_code = False
    for number, line in enumerate(lines[start:], start=start + 1):
        text = line.strip()
        if text.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not text or line.startswith("    "):
            continue
        yield number, text


def running_text(lines: list[str], start: int = 0):
    """The lines of running text: not a heading, a table, a list or code."""
    for number, text in outside_code(lines, start):
        if text[0] in "#|><" or text == "---" or re.match(r"([-*+]|\d+[.)])\s", text):
            continue
        yield number, text


def first_prose(lines: list[str]) -> str:
    """The first line of running text that is not a placeholder."""
    for _, text in running_text(lines):
        if not PLACEHOLDER.match(text):
            return text
    return ""


def blanks(text: str, labels: set[str]) -> list[str]:
    """The bracketed pieces of one line that read as a template's blank.

    A blank stands alone in its line, list item, table cell or bold, opens a
    heading, or is three words or more after a colon or with a capital first.
    Links, footnotes, checkboxes, numbers, a few words in brackets inside a
    sentence and what a transcript marks in brackets are left alone, since
    people write those too.
    """
    if LINK_LABEL.match(text):
        return []
    heading = text.startswith("#")
    units = text.strip("|").split("|") if text.startswith("|") else [MARKERS.sub("", text)]
    found = []
    for unit in units:
        bare = unit.strip().strip("*_").rstrip(".,:;").strip()
        for match in SQUARE.finditer(unit):
            inner = match.group(1).strip()
            if inner.lower() in ("", "x") or inner[0] == "^" or inner.casefold() in labels:
                continue
            if not LETTER.search(inner) or SPOKEN.match(inner):
                continue
            before, after = unit[:match.start()], unit[match.end():]
            alone = bare == match.group(0)
            in_bold = before.endswith(("*", "_")) and after.startswith(("*", "_"))
            opens_heading = heading and not before.strip("*_ ")
            long = len(inner.split()) >= 3 and (before.rstrip().endswith(":") or inner[0].isupper())
            if alone or in_bold or opens_heading or long:
                found.append(match.group(0))
    return found


def form_fields() -> frozenset[str]:
    """The blanks of the template a project's context.md starts from, as they are written."""
    if form_fields.found is None:
        here = os.path.dirname(os.path.abspath(__file__))
        form_fields.found = frozenset()
        for parts in FORM_SOURCES:
            path = os.path.join(here, *parts, FORM)
            if os.path.isfile(path):
                with open(path, encoding="utf-8", errors="replace") as f:
                    form_fields.found = frozenset(m.group(0) for m in SQUARE.finditer(f.read()))
                break
    return form_fields.found


form_fields.found = None


def quote(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_QUOTE else text[:MAX_QUOTE].rsplit(" ", 1)[0] + "..."


def leftovers(lines: list[str], body: int = 0, open_fields: frozenset[str] = frozenset()) -> list[str]:
    """What a template or a chat left behind in a document, one note for each kind.

    `open_fields` are blanks the document is allowed to keep: the fields of a
    form nobody has an answer to yet. A heading is never one of them, since a
    title is known from the start.
    """
    labels = {m.group(1).strip().casefold() for m in map(LINK_LABEL.match, lines) if m}
    empty: list[tuple[int, str]] = []
    dates: list[tuple[int, str]] = []
    tags: list[tuple[int, str]] = []
    markup: list[tuple[int, str]] = []
    for number, raw in outside_code(lines):
        text = CODE_SPAN.sub(" ", raw)
        here = blanks(text, labels)
        empty += [(number, piece) for piece in here if raw.startswith("#") or piece not in open_fields]
        for piece in here:
            text = text.replace(piece, " ")
        dates += [(number, m.group(0)) for m in BLANK_DATE.finditer(text)]
        tags += [(number, m.group(1)) for m in CHAT_TAG.finditer(text)]
        markup += [(number, m.group(0)) for m in CHAT_MARKUP.finditer(text)]

    def more(hits: list) -> str:
        return f", and {len(hits) - 1} more" if len(hits) > 1 else ""

    notes: list[str] = []
    if len(empty) == 1:
        notes.append(f"a placeholder from a template is still there on line {empty[0][0]}: {quote(empty[0][1])}")
    elif empty:
        notes.append(f"{len(empty)} placeholders from a template are still there, "
                     f"the first on line {empty[0][0]}: {quote(empty[0][1])}")
    prose = list(running_text(lines, body))
    chat = []
    if prose and OPENING.match(prose[0][1]):
        chat.append(prose[0])
    if prose and CLOSING.search(prose[-1][1]) and prose[-1] not in chat:
        chat.append(prose[-1])
    for number, text in chat:
        notes.append(f"line {number} is written to the person in the chat, not to a reader: \"{quote(text)}\"")
    if dates:
        notes.append(f"line {dates[0][0]} has a date that was never filled in: {dates[0][1]}{more(dates)}")
    if tags:
        notes.append(f"line {tags[0][0]} has a link that came through a chatbot ({tags[0][1]}){more(tags)}. "
                     "Check that the page says what the document says, then drop the tag")
    if markup:
        notes.append(f"line {markup[0][0]} holds a chatbot's own words or markup: {markup[0][1]}{more(markup)}")
    return notes


def shorten(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= MAX_DESCRIPTION:
        return text
    cut = text[:MAX_DESCRIPTION].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.") + "..."


def describe(path: str) -> dict:
    """What the index says about one document."""
    with open(path, "rb") as f:
        data = f.read()
    lines = data.decode("utf-8", errors="replace").splitlines()
    header, body = read_header(lines)
    from_header = bool(header.get("description"))
    return {
        "description": shorten(header.get("description") or first_prose(lines[body:])),
        "from_header": from_header,
        "date": header.get("date", ""),
        "status": header.get("status", "").lower(),
        "size": len(data),
        "leftovers": leftovers(lines, body, form_fields() if os.path.basename(path) == FORM else frozenset()),
    }


def order(names: list[str]) -> list[str]:
    fixed = [n for n in FIXED if n in names]
    return fixed + sorted((n for n in names if n not in FIXED), key=str.lower)


def collect(settings: dict) -> list[tuple[str, list[tuple[str, dict]]]]:
    """Every markdown document under the work folder, as (group, [(path, facts)]).

    The first group is "" for documents directly in the work folder. The rest
    are the project folders, each with the documents in it and below it.
    """
    root = settings["root"]
    folder = settings["work_folder"]
    top = os.path.join(root, folder)
    groups: list[tuple[str, list[tuple[str, dict]]]] = []
    if not os.path.isdir(top):
        return groups

    def entry(*parts: str) -> tuple[str, dict]:
        return "/".join((folder,) + parts), describe(os.path.join(top, *parts))

    names = sorted(os.listdir(top), key=str.lower)
    shared = [n for n in names if n.lower().endswith(".md") and n not in (INDEX_NAME, LOG_NAME)
              and os.path.isfile(os.path.join(top, n))]
    groups.append(("", [entry(n) for n in order(shared)]))
    for project in names:
        if project.startswith(".") or not os.path.isdir(os.path.join(top, project)):
            continue
        found: list[tuple[str, dict]] = []
        for here, folders, files in os.walk(os.path.join(top, project)):
            folders[:] = sorted((d for d in folders if not d.startswith(".")), key=str.lower)
            below = os.path.relpath(here, top).replace(os.sep, "/").split("/")
            for name in order([f for f in files if f.lower().endswith(".md")]):
                found.append(entry(*below, name))
        if found:
            groups.append((project, found))
    return groups


def line_for(path: str, facts: dict) -> str:
    notes = []
    if facts["status"] and facts["status"] != "current":
        notes.append(facts["status"])
    if facts["date"]:
        notes.append(facts["date"])
    tail = f" [{', '.join(notes)}]" if notes else ""
    return f"- `{path}`: {facts['description'] or '(no description)'}{tail}"


def render(settings: dict, groups: list[tuple[str, list[tuple[str, dict]]]]) -> str:
    folder = settings["work_folder"]
    out = [
        "# Index",
        "",
        f"One line per document in `{folder}/`, grouped by project. Built from the documents by "
        f"{MARK}, never edited by hand. A note in square brackets "
        "gives a document's status when it is not current, and the date it was last true.",
        "",
        f"The log is not listed. Search `{folder}/log.md`, do not read it whole.",
    ]
    for project, documents in groups:
        if not documents:
            continue
        out += ["", f"## {project}" if project else "## Shared", ""]
        out += [line_for(path, facts) for path, facts in documents]
    return "\n".join(out) + "\n"


def problems(settings: dict, groups: list[tuple[str, list[tuple[str, dict]]]]) -> list[str]:
    """What a script can tell is wrong, one line each."""
    found: list[str] = []
    index_path = os.path.join(settings["root"], settings["work_folder"], INDEX_NAME)
    rel_index = f"{settings['work_folder']}/{INDEX_NAME}"
    if not os.path.isfile(index_path):
        found.append(f"{rel_index}: missing, build it")
    else:
        with open(index_path, encoding="utf-8", errors="replace") as f:
            current = f.read().replace("\r\n", "\n")
        if not is_ours(current):
            found.append(f"{rel_index}: written by hand, not by this script. Rename it so the index can be built")
        elif current != render(settings, groups):
            found.append(f"{rel_index}: out of date, rebuild it")
    for _, documents in groups:
        for path, facts in documents:
            name = path.rsplit("/", 1)[-1]
            if not facts["description"]:
                found.append(f"{path}: no description")
            elif name not in FIXED and not facts["from_header"]:
                found.append(f"{path}: no header, the description is taken from the first line of text")
            if facts["size"] > LARGE:
                found.append(f"{path}: {facts['size'] // 1000} KB, too large to be read whole, split it")
            found += [f"{path}: {note}" for note in facts["leftovers"]]
    log_path = os.path.join(settings["root"], settings["work_folder"], LOG_NAME)
    if os.path.isfile(log_path) and os.path.getsize(log_path) > LARGE:
        found.append(f"{settings['work_folder']}/{LOG_NAME}: {os.path.getsize(log_path) // 1000} KB, "
                     "search it, do not read it whole")
    return found


def say(text: str) -> None:
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    unknown = [a for a in args if a != "--check"]
    if unknown:
        say(f"build_index.py takes only --check, not {' '.join(unknown)}")
        return 2
    config = kitlib.find_config()
    if not config:
        say("No workspace.yaml found here or above. Run this from inside a workspace.")
        return 2
    settings = kitlib.load_settings(config)
    groups = collect(settings)
    if "--check" in args:
        found = problems(settings, groups)
        for line in found:
            say(line)
        if not found:
            say("The index matches the folder, every document has a description, "
                "and none holds what a template or a chat left behind.")
        return 1 if found else 0
    top = os.path.join(settings["root"], settings["work_folder"])
    if not os.path.isdir(top):
        say(f"There is no {settings['work_folder']}/ folder to index.")
        return 2
    text = render(settings, groups)
    path = os.path.join(top, INDEX_NAME)
    count = sum(len(documents) for _, documents in groups)
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            current = f.read().replace("\r\n", "\n")
        if not is_ours(current):
            say(f"{settings['work_folder']}/{INDEX_NAME} was written by hand, so it is left alone. "
                "Rename it, then run this again.")
            return 1
        if current == text:
            say(f"{settings['work_folder']}/{INDEX_NAME} is up to date, {count} documents.")
            return 0
    with open(path, "wb") as f:
        f.write(text.encode("utf-8"))
    say(f"Wrote {settings['work_folder']}/{INDEX_NAME}, {count} documents.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
