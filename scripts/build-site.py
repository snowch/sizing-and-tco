#!/usr/bin/env python3
"""The book as static pages, rendered from MyST's parse rather than MyST's theme.

    python3 scripts/build-site.py                    # every page, into _build/static/
    python3 scripts/build-site.py --only ch02        # one page, to look at
    python3 scripts/build-site.py --out DIR

This is the published site, not a preview of one: the deploy runs this file against the same
parse ``make check`` does. It rests on two facts:

**The renderer is ``bench/render.py``.** It walks MyST's AST and emits HTML, and it raises on a
node type it does not know, so content cannot silently disappear. This module wraps what it
returns in the site's chrome — navigation, contents, search, the run control — and writes the
pages.

**The half of MyST that matters runs offline.** ``myst build --strict`` without ``--html``
produces the AST and resolves all of the book's cross-references; only the *theme* needs the
template registry. So keeping MyST as a parser costs nothing and keeps the check that catches a
broken reference, while rendering here makes the published page buildable and inspectable on a
laptop — which the themed build was not.

What that buys, beyond weight: the page is not somebody else's React application. Nothing
hydrates, so a script in the page can read and write it, which is what every interactive part of
the book depends on.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bench import render as renderer  # noqa: E402
from bench.outline import APPENDICES, BY_SLUG, CHAPTERS, PART_PAGES  # noqa: E402
from bench.reading import BUTTON as TEXT_BUTTON  # noqa: E402
from bench.reading import PARENT as TEXT_PARENT  # noqa: E402
from bench.stamp import shown  # noqa: E402
from bench.tables import GLOSSARY  # noqa: E402
from bench.theme import BUTTON, FRAME, PARENT, both_ways  # noqa: E402
from sizing.playground.toolkit import (  # noqa: E402
    BOOT,
    PYODIDE,
    offline_manifest,
    problem_chapters,
    problem_files,
    problem_pieces,
    problem_wheels,
    sources,
    wheels,
)

DEFAULT_OUT = ROOT / "_build" / "static"


#: The command under a tested problem, as every chapter writes it. ``-m problem`` is part of the
#: form rather than optional: it runs the reader's tests and deselects the book's own, which is
#: what the Check on the page counts, so a desk and the page give the same verdict. A command
#: written without it does not match, and the problem loses its Check, which a test catches.
COMMAND = re.compile(r"python3 -m pytest (tests/[a-z_]+/test_problem_\d+_[a-z_]+\.py) -m problem")


def problem_excerpts(source: str, page: dict) -> list[dict]:
    """The command under each tested problem, marked with the piece of the stubs file it grades.

    A chapter's problems are tests, and under each one the chapter writes the command that runs
    it. The command names the test file; the test file imports what it grades from the stubs
    file beside it; so the page can put that piece under the problem, editable, with a button
    that runs the same test here. The command stays on the page as a one-line note under the
    Check, because at a desk it is the same check. The last problem in every chapter has no
    test, so no command, and gets nothing.
    """
    slug = Path(source).stem
    if slug not in problem_chapters():
        return []
    graded = {block["test"]: block for block in problem_pieces(slug)}
    whole = (ROOT / "tests" / slug / "stubs.py").read_text()
    found = []
    for node in walk(page.get("mdast", page)):
        if node.get("type") != "code":
            continue
        match = COMMAND.fullmatch(str(node.get("value", "")).strip())
        if not match or match.group(1) not in graded:
            continue
        block = graded[match.group(1)]
        node["_problem"] = {
            "test": block["test"],
            "stubs": block["stubs"],
            "pieces": [
                {**piece, "text": whole[piece["start"] : piece["end"]]} for piece in block["pieces"]
            ],
            "files": block["files"],
        }
        found.append(node)
    return found


def problem_set(slug: str) -> str:
    """What a chapter's Check fetches: the toolkit's modules and every file its tests read.

    A file beside the pages rather than a script inside one, because a test that reads a stamped
    model result reads half a megabyte of it, and a reader who never presses Check should not
    carry that in the page. The worker keeps it with the pages, so it is there offline.
    """
    return json.dumps(
        {"modules": sources(), "files": problem_files(slug)},
        ensure_ascii=False,
        separators=(",", ":"),
    )


#: Where each chapter's video summary is kept: ``<label>-<slug>.mp4``, stored in Git LFS
#: (``.gitattributes``). A chapter with no file there, or with only an LFS pointer because the
#: checkout did not fetch LFS files, shows no video.
VIDEOS = ROOT / "chapters" / "notebooklm"

#: The one page outside ``chapters/`` with a video: the book's overview, on the Preface.
PREFACE = "index.md"


def video_for(source: str) -> Path | None:
    """The page's video, if there is a real one: matched by slug, never by chapter number."""
    if source == PREFACE:
        slug = "preface"
    elif source.startswith("chapters/"):
        slug = Path(source).stem.replace("_", "-")
    else:
        return None
    for path in sorted(VIDEOS.glob("*.mp4")):
        if re.fullmatch(rf"(?:ch\d+-)?{re.escape(slug)}", path.stem):
            with path.open("rb") as head:
                if head.read(40).startswith(b"version https://git-lfs"):
                    return None  # a pointer: the LFS object was not fetched
            return path
    return None


def with_video(body: str, video: str) -> str:
    """The video as the first thing under the title: after the "builds on" line if the page has
    one, else after its heading. The Preface has neither in its body, because its heading is
    added later from the front matter, and looking for one there put the video inside the
    tagline's opening tag."""
    line = body.find('class="builds-on"')
    if line >= 0:
        at = body.index("</p>", line) + len("</p>")
    elif "</h1>" in body:
        at = body.index("</h1>") + len("</h1>")
    else:
        at = 0
    return body[:at] + video + body[at:]


def video_html(path: Path, source: str = "") -> str:
    """The video under a page's title, said to be generated, and said to need the network."""
    what = (
        "A short video overview of the book, generated from its pages by an AI tool. The pages "
        "are the authority"
        if source == PREFACE
        else "A video summary of this chapter, generated from the page by an AI tool (<a "
        'href="preface.html#how-this-book-was-made">how it was made</a>). The page is the '
        "authority"
    )
    return (
        '<figure class="video"><video controls preload="none" '
        f'src="videos/{html.escape(path.name)}"></video><figcaption>{what}; the video needs a '
        "network connection.</figcaption></figure>"
    )


#: The page after the last chapter: the book's pointer to building a model of your own.
CLOSING = "closing.md"


def nav() -> list[dict]:
    """The book's structure, from the outline rather than from the table of contents.

    bench/outline.py is where this book keeps what it is: parts, the chapters under them, and the
    appendices. The theme derived the same tree from myst.yml; deriving it here from the outline
    means a chapter cannot appear in the navigation without appearing in the tests that check it.
    """
    out = [
        # The cover is where the book starts, so the list starts there too. It was the one page a
        # reader could reach only by the title in the header, which does not look like a link.
        {"title": "Cover", "href": href_for("cover.md"), "children": []},
        {
            "title": "Preface",
            "href": href_for("index.md"),
            "children": [],
        },
    ]
    for part in PART_PAGES:
        out.append(
            {
                "title": part.title,
                "href": href_for(part.path),
                "children": [
                    {"title": f"{c.label} · {c.title}", "href": href_for(c.path)}
                    for c in CHAPTERS
                    if c.part == part.title
                ],
            }
        )
    # The closing page stands alone between the last part and the appendices, as the preface
    # stands before the first. Its title is its own front matter's, so the two cannot differ.
    closing = yaml.safe_load((ROOT / CLOSING).read_text().split("---")[1])
    out.append({"title": closing["title"], "href": href_for(CLOSING), "children": []})
    out.append(
        {
            "title": "Appendices",
            "href": None,
            "children": [
                {"title": f"{a.label} · {a.title}", "href": href_for(a.path)} for a in APPENDICES
            ],
        }
    )
    return out


#: The pages whose leading heading is their own title, written out with the chapter number.
TITLED_PAGES = frozenset(c.path for c in (*CHAPTERS, *APPENDICES))
#: The glossary: the page term links point at, and the one page they are never added to.
GLOSSARY_PAGE = next(a.path for a in APPENDICES if a.anchor == "appendix-g-glossary")


def promote_headings(page: dict) -> None:
    """Make a chapter's leading heading the page's `h1`, and move its sections up to match.

    MyST parses a chapter's title as a depth-2 heading, so without this every page has sections
    at `h3` and no `h1` at all: the document has no outline, and nothing in the type scale can
    tell a section from a subsection because they sit one step apart at the bottom of it.
    Call it after the contents list has been taken, which reads the depths as MyST wrote them.
    """
    for node in walk(page.get("mdast", page)):
        if node.get("type") == "heading":
            node["depth"] = max(1, int(node.get("depth", 1)) - 1)


def title_for(source: str, page: dict) -> str:
    """What this page is called: in the navigation, in the tab, and in a search result."""
    for item in (*CHAPTERS, *APPENDICES):
        if item.path == source:
            return f"{item.label} \u00b7 {item.title}"
    return str(page.get("frontmatter", {}).get("title") or "Sizing and TCO")


def href_for(source: str) -> str:
    """Where a source file is published. Flat, and named for the slug a reader sees."""
    stem = Path(source).stem
    if source == "cover.md":
        return "index.html"
    if source == "index.md":
        return "preface.html"
    return f"{stem.replace('_', '-')}.html"


def page_names(index: dict[str, dict], sources: list[str]) -> dict[str, str]:
    """Where a cross-reference lands: MyST's slug for each page, mapped to where it is published.

    A link's URL ends in the slug MyST gave the page, not in the name this build publishes it
    under, and for two pages those differ. MyST calls the first page in the table of contents
    `index`, and this build publishes the cover as index.html and the preface as preface.html.
    Keyed by the published name, a link to the preface opened the cover.
    """
    return {
        str(index[s].get("slug") or Path(href_for(s)).stem): href_for(s)
        for s in sources
        if s in index
    }


#: Node types whose text is never a glossary link: code, headings, text that is already a link
#: or a title, and tables. A table is data, not prose, and the vocabulary test skips it for the
#: same reason: its cells use words in the senses a model needs (bytes per sample, a trace
#: sample rate), and a column heading is no place to send a reader away.
UNLINKED = frozenset(
    {"inlineCode", "code", "link", "crossReference", "heading", "admonitionTitle", "image", "table"}
)


def term_id(term: str) -> str:
    """The anchor a glossary row carries, and a term link points at."""
    return "term-" + re.sub(r"[^a-z]+", "-", term.lower()).strip("-")


def link_terms(source: str, page: dict) -> None:
    """Link the first mention of each glossary term to its entry, on pages after its chapter.

    The vocabulary ration says a term arrives where a model needs it and never as a definition,
    so a page gets the link only when it comes after the chapter that introduces the term in
    the reading order, and the text it links is the page's own. The meaning rides as the link's
    title. Nothing inside code, a heading, an existing link or a box's title is touched, and the
    glossary itself is left alone.
    """
    order = renderer.page_order()
    if source not in order or source == GLOSSARY_PAGE:
        return
    position = order.index(source)
    linkable = {
        term: meaning
        for term, (slug, meaning, _plain) in GLOSSARY.items()
        if order.index(BY_SLUG[slug].path) < position
    }
    if not linkable:
        return
    longest_first = sorted(linkable, key=len, reverse=True)
    pattern = re.compile(
        r"\b(" + "|".join(re.escape(term) for term in longest_first) + r")(s?)\b", re.IGNORECASE
    )
    _link_in(page.get("mdast", page), pattern, linkable, set())


def _link_in(node, pattern: re.Pattern, linkable: dict[str, str], done: set[str]) -> None:
    if isinstance(node, list):
        for item in node:
            _link_in(item, pattern, linkable, done)
        return
    if not isinstance(node, dict) or node.get("type") in UNLINKED:
        return
    children = node.get("children")
    if not isinstance(children, list):
        return
    out, exempt = [], False
    for child in children:
        if exempt:
            # `% word-ok:` says the block after it uses a word in another sense, a scrape's
            # samples or a scrape interval, so a link to the glossary's meaning would be wrong.
            # The block keeps its words as they are, and the next mention gets the link.
            out.append(child)
            exempt = False
        elif isinstance(child, dict) and child.get("type") == "text":
            out.extend(_split_text(child, pattern, linkable, done))
        else:
            _link_in(child, pattern, linkable, done)
            out.append(child)
        if isinstance(child, dict) and child.get("type") == "comment":
            exempt = str(child.get("value", "")).strip().startswith("word-ok:")
    node["children"] = out


def _split_text(text: dict, pattern: re.Pattern, linkable: dict[str, str], done: set[str]) -> list:
    """The text node as it was, or cut around the first mention of each term still unlinked."""
    value = str(text.get("value", ""))
    pieces, last = [], 0
    for match in pattern.finditer(value):
        term = match.group(1).lower()
        if term in done:
            continue
        done.add(term)
        if match.start() > last:
            pieces.append({"type": "text", "value": value[last : match.start()]})
        pieces.append(
            {
                "type": "link",
                "url": f"/{Path(GLOSSARY_PAGE).stem.replace('_', '-')}#{term_id(term)}",
                "_term": linkable[term],
                "children": [{"type": "text", "value": match.group(0)}],
            }
        )
        last = match.end()
    if not pieces:
        return [text]
    if last < len(value):
        pieces.append({"type": "text", "value": value[last:]})
    return pieces


def anchor_glossary_rows(body: str) -> str:
    """Give each row of the rendered glossary table the id its term links point at."""
    return re.sub(
        r"<tr><td><strong>([^<]+)</strong>",
        lambda m: f'<tr id="{term_id(m.group(1))}"><td><strong>{m.group(1)}</strong>',
        body,
    )


def builds_on(source: str) -> str:
    """One line under a chapter's title naming the chapters it assumes, from the outline.

    The outline records what each chapter needs and a test holds it pointing backwards; until
    now nothing showed it to a reader. The line is derived here rather than typed into the
    page, for the reason every chapter number is: typed, it would go stale the first time a
    chapter moved or a dependency changed.
    """
    chapter = next((c for c in CHAPTERS if c.path == source), None)
    if chapter is None or not chapter.needs:
        return ""
    by_slug = {c.slug: c for c in CHAPTERS}
    links = [
        f'<a href="{href_for(by_slug[slug].path)}" title="{html.escape(by_slug[slug].title)}">'
        f"{by_slug[slug].label}</a>"
        for slug in chapter.needs
    ]
    joined = links[0] if len(links) == 1 else ", ".join(links[:-1]) + " and " + links[-1]
    return f'<p class="builds-on">Builds on {joined}.</p>'


def contents_of(page: dict) -> list[dict]:
    """The headings on one page, for the sidebar on the right: its sections and what is in them.

    The levels come from the page rather than from fixed depths. MyST puts a chapter's title at
    depth 2, its six sections at 3 and their subsections at 4, and this used to keep 2 and 3 --
    so the title went, the sections stayed, and every subsection in the book was missing. The
    introduction has no title heading at all, and lost its first section instead.

    The anchor comes from the renderer that writes the heading, not from a second slug function
    that agrees with it most of the time. The two did disagree: one collapsed a run of
    punctuation and the other did not, so every heading with a comma or a dash in it had a
    contents entry pointing at an id that was never written.
    """
    headings = []
    for node in walk(page.get("mdast", page)):
        if node.get("type") == "heading":
            text = "".join(t.get("value", "") for t in walk(node) if t.get("type") == "text")
            if text:
                headings.append(
                    {"depth": node["depth"], "text": text, "id": renderer.heading_id(node)}
                )
    if not headings:
        return []
    top = min(h["depth"] for h in headings)
    # A title is a page's one heading at its shallowest level, and it comes first. It is the page's
    # name, not a place in it, so the sections start one level down.
    titled = headings[0]["depth"] == top and sum(h["depth"] == top for h in headings) == 1
    first = top + 1 if titled else top
    return [
        {**h, "depth": 2 + h["depth"] - first} for h in headings if first <= h["depth"] <= first + 1
    ]


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def in_order(node):
    """Every node, in the order a reader meets it. `walk` does not promise that; sections do."""
    if isinstance(node, dict):
        yield node
        for child in node.get("children") or []:
            yield from in_order(child)
    elif isinstance(node, list):
        for item in node:
            yield from in_order(item)


#: Text that belongs to a section rather than describing one. A code block is in: a reader
#: looking for `horizon_periods` is looking for the model file, not for the prose around it.
SEARCHABLE = ("text", "inlineCode", "code")


def sections_of(source: str, page: dict, title: str, href: str) -> list[dict]:
    """One record per section of one page, for the whole-book index.

    Section-level rather than page-level, because a hit in ch13 is no use unless it says *where*
    in ch13. Built before `promote_headings` runs, so the depths are still MyST's.
    """
    out = [{"p": title, "h": "", "u": href, "t": []}]
    # A chapter's leading heading is its own title, and belongs to the page record rather than
    # standing as a section of it. Recognised by position, not by comparing it with the title:
    # MyST curls the apostrophe in "Little's law" and the outline does not.
    skip_first = source in TITLED_PAGES
    titles: set[int] = set()  # nodes inside a heading: they name the section, they are not in it
    for node in in_order(page.get("mdast", page)):
        if id(node) in titles:
            continue
        kind = node.get("type")
        if kind == "heading":
            titles.update(id(n) for n in in_order(node) if n is not node)
            text = "".join(t.get("value", "") for t in in_order(node) if t.get("type") == "text")
            if not text:
                continue
            if skip_first:
                skip_first = False
                continue
            anchor = renderer.heading_id(node)
            out.append({"p": title, "h": text, "u": f"{href}#{anchor}", "t": []})
        elif kind in SEARCHABLE:
            value = str(node.get("value", "")).strip()
            if value:
                out[-1]["t"].append(value)
    for record in out:
        record["t"] = " ".join(record["t"])
    if not out[0]["t"] and len(out) > 1:
        # A chapter opens on its title and then straight into its first section, so the record
        # standing for the whole page has nothing to show. Borrow the opening prose: searching a
        # chapter's name should land on the chapter, not on whichever section says it most often.
        out[0]["t"] = out[1]["t"][:400]
    # A heading with no prose under it is a container for the sections below, and those are
    # indexed in their own right. A result with nothing to quote is not worth offering.
    return [r for r in out if r["t"]]


#: The runtime URL, the module list and the boot script come from one place,
#: sizing/playground/toolkit.py, and the boot goes into the page's head once, as a plain script,
#: so that the problems' checks, each a module of its own, share it.
BOOT_SCRIPT = f"<script>\n{BOOT}\n</script>"

#: The check under each tested problem. The chapter's tests, the model files they name and the
#: toolkit's modules come in one fetch on the first Check; pytest and what it imports are exact
#: wheels, pinned beside Pint's; and the verdict is pytest's own, test by test. Passed into the
#: page by replacement rather than through `.format`, so its braces are its own.
PROBLEMS = r"""
<script type="application/json" id="problem-spec">__SPEC__</script>
<script type="module">
// Not "problems": every heading carries an id made from its text, and the chapter's
// "## Problems" heading already has that one.
const SPEC = JSON.parse(document.getElementById("problem-spec").textContent);
let ready = null;

// The stubs file the tests import from: the file as the chapter ships it, with each piece the
// reader has typed into spliced back into the range it came from. Later ranges first, so earlier
// offsets stay valid. The same splice the model's Run does.
//
// One function can sit under two problems, when both grade it: ch12's 12.2 calls 12.1's answer.
// Those boxes are one range of the file shown twice, so the file takes that range once. Splicing
// both corrupted it: the second splice cut at offsets the first had already moved, leaving a
// SyntaxError in a line the reader never wrote, or the untouched copy over the reader's edit.
function splice(whole, pieces) {
  const once = new Map();
  for (const p of pieces) once.set(p.start + ":" + p.end, p);
  let out = whole;
  for (const p of [...once.values()].sort((a, b) => b.start - a.start)) {
    out = out.slice(0, p.start) + p.text.replace(/\n$/, "") + out.slice(p.end);
  }
  return out;
}

function assembleStubs() {
  const pieces = [...document.querySelectorAll("pre.stub")]
    .map((el) => ({start: +el.dataset.start, end: +el.dataset.end, text: el.innerText}));
  return splice(SPEC.whole, pieces);
}

// The other boxes showing the same range, which keep what the reader types in this one, so the
// two copies on the page never disagree about what the file holds.
function twins(pre) {
  return [...document.querySelectorAll("pre.stub")].filter((other) => other !== pre
    && other.dataset.start === pre.dataset.start && other.dataset.end === pre.dataset.end);
}

// The files a reader edits whole, a model fragment or a fixture, as the grader writes them:
// path under the tests' root to what the block now holds.
function assembleFiles() {
  const out = {};
  for (const el of document.querySelectorAll("pre.stub-file")) {
    out[el.dataset.path] = el.innerText.replace(/\n$/, "") + "\n";
  }
  return out;
}

// The chapter's problem set, then the runtime this tab may already have started for the model,
// then the test runner. Each once per page, whichever Check is pressed first.
async function boot(say) {
  say("Fetching the chapter\u2019s tests\u2026");
  const response = await fetch(SPEC.set);
  if (!response.ok) throw new Error(SPEC.set + " " + response.status);
  const set = await response.json();
  const pyodide = await shareToolkit({
    pyodideUrl: SPEC.pyodide, modules: set.modules, results: {}, wheels: SPEC.wheels,
    files: set.files, status: say,
  });
  say("Fetching the test runner\u2026");
  await pyodide.loadPackage(SPEC.runner);
  await pyodide.runPythonAsync("from sizing.playground.driver import grade");
  return pyodide;
}

function put(parent, tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text) el.textContent = text;   // a message about the reader's file is text, never markup
  parent.appendChild(el);
  return el;
}

function list(box, tests) {
  const ul = put(box, "ul", "tests");
  for (const t of tests) {
    const item = put(ul, "li", t.outcome);
    put(item, "span", "name", t.name);
    if (t.message) put(item, "pre", "trace", t.message);
    if (t.output) put(item, "pre", "printed", t.output);
  }
}

// A test file holds the reader's tests, marked `problem`, and the book's own scaffolding
// beside them, which asserts that the problem is answerable at all. Only the first kind is
// the reader's to pass, so only that kind is counted: counting both told a reader who had
// typed nothing that four of six tests passed. A scaffolding test that fails is a fault in
// the book, and is shown separately as one. Kept apart from the drawing so a test can run it.
function score(tests) {
  const yours = tests.filter((t) => t.problem);
  const passed = yours.filter((t) => t.outcome === "passed").length;
  const book = tests.filter((t) => !t.problem && t.outcome !== "passed");
  return {yours, passed, book, solved: yours.length > 0 && passed === yours.length};
}

function show(problem, report) {
  const box = problem.querySelector(".verdicts");
  box.textContent = "";
  if (report.problems.length) {
    put(box, "p", "verdict bad", "The tests could not start.");
    for (const p of report.problems) put(box, "pre", "trace", p.message);
  } else {
    const {yours, passed, book, solved} = score(report.tests);
    put(box, "p", "verdict " + (solved ? "good" : "bad"),
        solved ? "Solved. Every test passes." : passed + " of " + yours.length + " tests pass.");
    list(box, yours);
    if (book.length) {
      put(box, "p", "verdict bad",
          "The book's own checks failed here. That is a fault in the book, not in your answer.");
      list(box, book);
    }
  }
  const all = put(box, "details", "all");
  put(all, "summary", "", "Everything pytest said");
  put(all, "pre", "terminal", report.output);
}

async function check(problem) {
  const buttons = document.querySelectorAll(".check-here");
  for (const b of buttons) b.disabled = true;
  const box = problem.querySelector(".verdicts");
  const say = (text) => { box.textContent = text; };
  try {
    ready = ready || boot(say);
    const pyodide = await ready;
    say("Checking\u2026");
    pyodide.globals.set("_stubs", assembleStubs());
    pyodide.globals.set("_test", problem.dataset.test);
    pyodide.globals.set("_files", JSON.stringify(assembleFiles()));
    show(problem, JSON.parse(await pyodide.runPythonAsync("grade(_stubs, _test, files=_files)")));
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    box.textContent = "Python did not start: " + error;
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } finally {
    for (const b of buttons) b.disabled = false;
  }
}

for (const problem of document.querySelectorAll(".problem")) {
  for (const pre of problem.querySelectorAll("pre.stub, pre.stub-file")) {
    const edited = (box) => {
      const block = box.closest(".editable-block");
      block.classList.add("changed");
      block.querySelector(".hint").textContent = "edited";
    };
    pre.addEventListener("input", () => {
      edited(pre);
      if (!pre.classList.contains("stub")) return;
      for (const twin of twins(pre)) {
        twin.textContent = pre.innerText;
        edited(twin);
      }
    });
  }
  for (const button of problem.querySelectorAll(".check-here")) {
    button.addEventListener("click", () => check(problem));
  }
}
</script>
"""


#: Whole-book search, over `search.json`. Not an inverted index: the book's prose is 300 KB, so
#: matching the text directly is smaller than an index over it and there is nothing to keep in
#: step. Passed into the page as a value, never through `.format`, so its braces are its own.
SEARCH = r"""<script>
(() => {
  const dialog = document.getElementById("find");
  const box = document.getElementById("find-q");
  const list = document.getElementById("find-results");
  const opener = document.getElementById("find-open");
  let index = null, fetching = null, chosen = 0;
  opener.hidden = false;   // it does nothing without this script, so it is not there without it

  const typing = (el) =>
    !!el && (el.isContentEditable || /^(input|textarea|select)$/i.test(el.tagName));

  function open() {
    if (!dialog.open) dialog.showModal();
    box.focus();
    box.select();
    fetching = fetching || fetch("search.json")
      .then((r) => r.json())
      .then((d) => { index = d; draw(); })
      .catch(() => { index = []; draw(); });
    draw();
  }

  opener.addEventListener("click", open);
  document.addEventListener("keydown", (event) => {
    if (dialog.open || typing(document.activeElement)) return;
    if (event.key === "/" || ((event.metaKey || event.ctrlKey) && event.key === "k")) {
      event.preventDefault();
      open();
    }
  });

  // The book's own prose, so `<` in it is text. Built as nodes rather than markup for that
  // reason, with each matched run wrapped where it falls.
  function into(parent, text, terms) {
    const low = text.toLowerCase();
    let at = 0;
    while (at < text.length) {
      let next = -1, width = 0;
      for (const term of terms) {
        const found = low.indexOf(term, at);
        if (found >= 0 && (next < 0 || found < next)) { next = found; width = term.length; }
      }
      if (next < 0) break;
      parent.appendChild(document.createTextNode(text.slice(at, next)));
      const hit = document.createElement("mark");
      hit.textContent = text.slice(next, next + width);
      parent.appendChild(hit);
      at = next + width;
    }
    parent.appendChild(document.createTextNode(text.slice(at)));
  }

  function excerpt(text, terms) {
    const low = text.toLowerCase();
    let first = -1;
    for (const term of terms) {
      const found = low.indexOf(term);
      if (found >= 0 && (first < 0 || found < first)) first = found;
    }
    const from = first < 0 ? 0 : Math.max(0, first - 60);
    const cut = text.slice(from, from + 200);
    return (from > 0 ? "\u2026" : "") + cut + (from + 200 < text.length ? "\u2026" : "");
  }

  function score(record, terms) {
    const heading = (record.h || "").toLowerCase();
    const body = (record.t || "").toLowerCase();
    const page = record.p.toLowerCase();
    const all = page + " " + heading + " " + body;
    if (!terms.every((term) => all.includes(term))) return 0;
    let points = 1;
    for (const term of terms) {
      if (heading.includes(term)) points += 40;
      if (page.includes(term)) points += record.h ? 25 : 70;
      points += Math.min(8, body.split(term).length - 1);
    }
    return points;
  }

  function say(message) {
    const note = document.createElement("p");
    note.className = "find-note";
    note.textContent = message;
    list.appendChild(note);
  }

  function draw() {
    const query = box.value.trim().toLowerCase();
    list.textContent = "";
    chosen = 0;
    if (!query) { say("Type to search the book. Enter opens, Esc closes."); return; }
    if (!index) { say("Fetching the index\u2026"); return; }
    const terms = query.split(/\s+/).filter(Boolean);
    const hits = index
      .map((record) => [score(record, terms), record])
      .filter(([points]) => points > 0)
      .sort((a, b) => b[0] - a[0])
      .slice(0, 40);
    if (!hits.length) { say("Nothing in the book matches that."); return; }
    for (const [, record] of hits) {
      const link = document.createElement("a");
      link.className = "hit";
      link.href = record.u;
      const where = document.createElement("div");
      where.className = "where";
      where.appendChild(document.createTextNode(record.p));
      if (record.h) {
        where.appendChild(document.createTextNode(" \u203a "));
        const section = document.createElement("strong");
        into(section, record.h, terms);
        where.appendChild(section);
      }
      const line = document.createElement("div");
      line.className = "excerpt";
      into(line, excerpt(record.t || "", terms), terms);
      link.append(where, line);
      list.appendChild(link);
    }
    mark();
  }

  function mark() {
    const hits = [...list.querySelectorAll("a.hit")];
    hits.forEach((hit, i) => hit.classList.toggle("on", i === chosen));
    if (hits[chosen]) hits[chosen].scrollIntoView({block: "nearest"});
  }

  box.addEventListener("input", draw);
  box.addEventListener("keydown", (event) => {
    const hits = [...list.querySelectorAll("a.hit")];
    if (!hits.length) return;
    if (event.key === "ArrowDown") { event.preventDefault(); chosen = (chosen + 1) % hits.length; mark(); }
    else if (event.key === "ArrowUp") { event.preventDefault(); chosen = (chosen + hits.length - 1) % hits.length; mark(); }
    else if (event.key === "Enter") { event.preventDefault(); hits[chosen].click(); }
  });
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
})();
</script>"""


#: The two rails, and whether the reader wants them. The chapter list is closed by default on a
#: phone and the button opens it over the page; where there is room it is open by default and the
#: same button closes it. This page's outline is on the right, and exists only where there is room
#: for it, so its button is there and nowhere else. Either choice is remembered — per browser, not
#: per page, and read before the page paints, so a reader who closed a rail does not watch it
#: close again on every chapter. A reader working through a wide graph closes both.
MENU = r"""<script>
try {
  const root = document.documentElement;
  if (localStorage.getItem("nav") === "closed") root.classList.add("nav-closed");
  if (localStorage.getItem("toc") === "closed") root.classList.add("toc-closed");
} catch (e) {}
document.addEventListener("DOMContentLoaded", () => {
  const root = document.documentElement, nav = document.getElementById("nav"),
        menu = document.getElementById("menu"), wide = matchMedia("(min-width: 58rem)");
  const shown = () =>
    wide.matches ? !root.classList.contains("nav-closed") : nav.classList.contains("open");
  const reflect = () => menu.setAttribute("aria-expanded", String(shown()));
  let away = null;
  menu.addEventListener("click", () => {
    if (wide.matches) {
      const closed = root.classList.toggle("nav-closed");
      try {
        if (closed) localStorage.setItem("nav", "closed"); else localStorage.removeItem("nav");
      } catch (e) {}
    } else {
      // On a phone the list sits above the chapter, so opening it partway down a page would
      // change nothing the reader can see. Opening takes them to it; closing puts them back.
      const here = scrollY;
      if (nav.classList.toggle("open")) {
        away = here;
        nav.scrollIntoView({ block: "start", behavior: "instant" });
      } else if (away !== null) {
        scrollTo({ top: away, behavior: "instant" });
        away = null;
      }
    }
    reflect();
    reflectOutline();
  });
  wide.addEventListener("change", reflect);
  reflect();

  const outline = document.getElementById("outline"), roomy = matchMedia("(min-width: 72rem)");
  // What the chapter must keep, whichever is the larger: the 860px an embedded model needs to
  // put its inputs beside its graph, or a hundred columns of code -- which is where the book's
  // own lines stop, so a reader who has to scroll one sideways is being shown a file the page
  // could have held. The second grows with the reading size, so it is measured rather than
  // assumed: a character's advance differs between the fonts in the monospace stack, and this
  // is the difference between a rule that holds on every machine and one that holds on mine.
  const MODEL_NEEDS = 860;
  const columnsNeed = () => {
    const pre = document.querySelector("#main pre");
    if (!pre) return 0;
    const cs = getComputedStyle(pre);
    const probe = document.createElement("span");
    probe.style.cssText = "position:absolute;visibility:hidden;white-space:pre;"
      + `font-family:${cs.fontFamily};font-size:${cs.fontSize}`;
    probe.textContent = "0".repeat(100);
    document.body.appendChild(probe);
    const hundred = probe.getBoundingClientRect().width;
    probe.remove();
    return hundred + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight)
                   + parseFloat(cs.borderLeftWidth) * 2;
  };
  // A media query cannot see the reader's text size -- `rem` inside one is fixed at 16px
  // whatever the reader has set -- so the one decision that depends on it is made here. The
  // rails' own widths are read rather than recomputed, and neither depends on whether the
  // outline is currently shown, so this does not chase itself between the two answers.
  const cramped = () => {
    if (!roomy.matches) return false;
    const style = getComputedStyle(root), main = document.getElementById("main");
    const px = (name) => parseFloat(style.getPropertyValue(name)) || 0;
    const pad = parseFloat(getComputedStyle(main).paddingLeft) * 2;
    const rails = (root.classList.contains("nav-closed") ? 0 : px("--nav")) + px("--toc");
    return window.innerWidth - rails - pad < Math.max(MODEL_NEEDS, columnsNeed());
  };
  const reflectOutline = () => {
    root.classList.toggle("toc-cramped", cramped());
    // Below the breakpoint, or with no room for it, the rail is not laid out at all, so neither
    // is the button: a control for something the reader cannot see is worse than no control.
    outline.hidden = !roomy.matches || root.classList.contains("toc-cramped");
    outline.setAttribute("aria-expanded", String(!root.classList.contains("toc-closed")));
  };
  addEventListener("resize", reflectOutline);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(reflectOutline);
  outline.addEventListener("click", () => {
    const closed = root.classList.toggle("toc-closed");
    try {
      if (closed) localStorage.setItem("toc", "closed"); else localStorage.removeItem("toc");
    } catch (e) {}
    reflectOutline();
  });
  roomy.addEventListener("change", reflectOutline);
  reflectOutline();
});
</script>"""

#: The button that takes something the column cannot hold and gives it the window. Every model
#: has one, because a model's graph is drawn at a fixed width and no column holds it. Anything
#: else gets one only when it is actually cut off at the chapter's width -- a wide table, a long
#: line of code, the model file a reader edits -- which the page can only know by measuring. It
#: keeps the same element rather than opening another page, so an edit in progress, a slider
#: already moved and the reader's place in the chapter all survive the trip.
EXPAND = r"""<script>
document.addEventListener("DOMContentLoaded", () => {
  const root = document.documentElement;
  let scrolled = 0;
  const label = (button, text, open) => {
    button.querySelector("span").textContent = text;
    button.setAttribute("aria-expanded", String(open));
  };
  // A model in the box is told when it has the window, because only then should it take its
  // height from the frame: embedded, it sizes itself to what it shows and reports that.
  const tell = (box, expanded) => {
    const frame = box.querySelector("iframe");
    if (frame && frame.contentWindow) frame.contentWindow.postMessage({ expanded }, "*");
  };
  // Expanded fills the screen, and on a phone it reads as a page of its own, so Back closes it
  // rather than leaving the chapter. Opening adds a history entry; every way of closing goes
  // back through it, so the entry never outlives the box and the next Back leaves as usual.
  const close = () => {
    if (!document.querySelector(".expanded")) return;
    if (history.state && history.state.expanded) history.back();
    else shut();
  };
  addEventListener("popstate", () => shut());
  const shut = () => {
    const open = document.querySelector(".expanded");
    if (!open) return;
    const button = open.querySelector(".expand");
    open.classList.remove("expanded");
    tell(open, false);
    root.classList.remove("model-open");
    label(button, "Expand", false);
    // It left the flow while it was open, so the page under it moved. Put the reader back
    // where they were rather than wherever the shorter page ended up.
    window.scrollTo(0, scrolled);
    button.focus();
  };
  const control = () => {
    const button = document.createElement("button");
    button.className = "expand";
    button.type = "button";
    button.setAttribute("aria-expanded", "false");
    button.innerHTML = '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">'
      + '<path d="M6 2H2v4M10 14h4v-4M2 10v4h4M14 6V2h-4" fill="none" stroke="currentColor"'
      + ' stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>'
      + "<span>Expand</span>";
    return button;
  };
  const wire = (box, button) => {
    button.addEventListener("click", () => {
      if (box.classList.contains("expanded")) { close(); return; }
      shut();
      scrolled = window.scrollY;
      history.pushState({ expanded: true }, "");
      box.classList.add("expanded");
      root.classList.add("model-open");
      tell(box, true);
      label(button, "Close", true);
    });
  };
  // Handle resize messages from embedded iframes
  addEventListener("message", (e) => {
    // A model that has the keyboard hears Escape itself and asks for the box to close.
    if (e.data && e.data.close === true && e.source) {
      const frame = Array.from(document.querySelectorAll("iframe")).find(f => f.contentWindow === e.source);
      if (frame && frame.closest(".expanded")) close();
      return;
    }
    if (e.data && "sizing" in e.data && e.source) {
      const frame = Array.from(document.querySelectorAll("iframe")).find(f => f.contentWindow === e.source);
      if (!frame) return;
      // A height is the content's, and the frame is border-box, so its own border goes on top.
      // null hands the height back to this page's stylesheet.
      frame.style.height = typeof e.data.sizing === "number"
        ? e.data.sizing + frame.offsetHeight - frame.clientHeight + "px" : "";
    }
  });
  // A model: the button is in the page already, drawn beside the frame it belongs to.
  for (const frame of document.querySelectorAll("iframe.viewer, iframe.futures")) {
    const figure = frame.closest("figure");
    const button = figure && figure.querySelector(".expand");
    if (!button) continue;
    button.hidden = false;   // it does nothing without this script, so it is not there without it
    wire(figure, button);
  }
  // Everything else: only where the content is wider than the column it was given. A block
  // with its own bar puts the button in the bar; one without is wrapped so it has somewhere.
  const cut = (el) => el.scrollWidth > el.clientWidth + 1;
  // A table never overflows: `width: max-content` with `max-width: 100%` makes it shrink to
  // the column and wrap every cell instead, so `cut` said no to 65 of the book's 96 tables
  // while a reader saw "USD / TB / month" broken over three lines. Ask each one what it would
  // be if nothing squeezed it.
  const squeezed = (el) => {
    if (el.tagName !== "TABLE") return cut(el);
    const had = el.style.maxWidth;
    el.style.maxWidth = "none";
    const wants = el.scrollWidth;
    el.style.maxWidth = had;
    return wants > el.clientWidth + 1;
  };
  // Two widths. Code, tables and files sit in the prose's column, and one that would be cut off
  // there takes the wide column instead -- never a third width. Measured here because only the
  // page knows the fonts it got; decided before the checks below, which then ask whether even
  // the wide column cuts it off.
  const promote = () => {
    for (const el of document.querySelectorAll(
      "#main > pre, #main > table, #main > .editable-block, #main > figure:has(> pre), "
      + "#main > figure:has(> table), #main > .problem .editable-block")) {
      el.classList.remove("wide");
      const inner = el.matches("pre, table") ? el : el.querySelector("pre, table");
      if (inner && squeezed(inner)) el.classList.add("wide");
    }
  };
  promote();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(promote);
  for (const block of document.querySelectorAll("#main .editable-block")) {
    const pre = block.querySelector("pre");
    if (!pre || !cut(pre)) continue;
    const button = control();
    block.querySelector(".editable-bar").appendChild(button);
    wire(block, button);
  }
  // A drawing is inlined at its own width and shrunk to the column, and its text shrinks with
  // it: at a phone's width a chart's labels drop to half the size they were drawn at, and a
  // model's whole graph is unreadable at any width. Open, it is drawn at the size it was made
  // for, and the box scrolls. Only where the shrinking costs something: the smallest text a
  // figure draws is ten units (`bench.diagrams.TEXT`), so a drawing kept to nine tenths of its
  // width or more still reads at nine pixels, and a control on it would be noise.
  const shrunk = (el) => {
    const svg = el.querySelector("svg");
    const natural = svg && svg.width.baseVal.value;
    return !!natural && svg.getBoundingClientRect().width < natural * 0.9;
  };
  for (const el of document.querySelectorAll("#main > .drawing")) {
    if (!shrunk(el)) continue;
    const box = document.createElement("div");
    box.className = "wide-block";
    el.replaceWith(box);
    const button = control();
    box.appendChild(button);
    box.appendChild(el);
    wire(box, button);
  }
  for (const el of document.querySelectorAll("#main > pre, #main > table, #main table")) {
    if (!squeezed(el)) continue;
    const box = document.createElement("div");
    box.className = "wide-block";
    el.replaceWith(box);
    // The control first, so it sits above the block rather than over the top of it.
    const button = control();
    box.appendChild(button);
    box.appendChild(el);
    wire(box, button);
  }
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
});
</script>"""


#: The offline control. A Run fetches the Python runtime the first time it is pressed and the
#: worker keeps whatever it fetched; this fetches the same files ahead of need, with a byte count
#: while it does, and says when everything is kept. Every file a Run needs is resolved from the
#: runtime's own lock file when the control is pressed, so a runtime upgrade cannot leave the
#: list stale, and the cache it fills is the one the worker serves a Run from.
OFFLINE = r"""<script>
document.addEventListener("DOMContentLoaded", () => {
  const spec = __SPEC__;
  const button = document.getElementById("offline");
  if (!button) return;
  const status = document.getElementById("offline-status");
  const feedback = document.getElementById("offline-feedback");
  let active = false, initiated = false;
  const say = (text, state) => {
    if (status.textContent !== text) status.textContent = text;
    button.dataset.state = state;
    button.title = text;
    feedback.textContent = text;
    feedback.hidden = !(initiated && (state === "busy" || state === "unavailable"));
  };
  if (!("caches" in window) || !("serviceWorker" in navigator)) return;
  const mb = (bytes) => Math.round(bytes / 1048576) + " MB";
  const CORE = ["pyodide.mjs", "pyodide.asm.js", "pyodide.asm.wasm", "python_stdlib.zip",
                "pyodide-lock.json"];
  const lockUrl = spec.pyodide + "pyodide-lock.json";

  // Every file a Run fetches: the runtime's own, the packages resolved from its lock file with
  // what they depend on, and the wheels the toolkit pins.
  function resolve(lock) {
    const wanted = new Set(), queue = [...spec.packages];
    while (queue.length) {
      const name = queue.pop();
      const entry = lock.packages[name];
      if (wanted.has(name)) continue;
      if (!entry || !entry.file_name) throw new Error("Runtime lock file is incomplete");
      wanted.add(name);
      queue.push(...(entry.depends || []));
    }
    return [
      ...CORE.map((file) => spec.pyodide + file),
      ...[...wanted].map((name) => spec.pyodide + lock.packages[name].file_name),
      ...spec.wheels,
    ];
  }

  // Whether everything is kept already, answered from the cache alone: opening a page fetches
  // nothing for this control.
  async function kept() {
    const cache = await caches.open(spec.cache);
    const lock = await cache.match(lockUrl);
    if (!lock || !lock.ok) return false;
    const found = await Promise.all(resolve(await lock.json()).map((url) => cache.match(url)));
    return found.every((response) => response && response.ok);
  }

  async function keep() {
    if (active) return;
    active = true;
    button.setAttribute("aria-disabled", "true");
    say("Keeping the Python runtime…", "busy");
    try {
      if (!navigator.onLine) throw new Error("No network");
      if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
      const cache = await caches.open(spec.cache);
      const lock = await fetch(lockUrl, {signal: AbortSignal.timeout(60000)});
      if (!lock.ok) throw new Error(lockUrl);
      await cache.put(lockUrl, lock.clone());
      let bytes = 0;
      for (const url of resolve(await lock.json())) {
        const cached = await cache.match(url);
        if (cached && cached.ok) continue;
        const response = await fetch(url, {signal: AbortSignal.timeout(60000)});
        if (!response.ok) throw new Error(url);
        await cache.put(url, response.clone());
        bytes += (await response.arrayBuffer()).byteLength;
        say("Keeping… " + mb(bytes), "busy");
      }
      if (!(await kept())) throw new Error("Saved files are incomplete");
      say("Kept offline. Activate to remove the saved runtime.", "ready");
    } catch (error) {
      say(navigator.onLine ? "Could not keep the runtime; activate Offline to retry." : "No network to keep it from. Reconnect and activate Offline to retry.", "unavailable");
    } finally {
      active = false;
      button.removeAttribute("aria-disabled");
    }
  }

  async function forget() {
    if (!confirm("Remove the Python runtime this browser keeps for offline use?")) return;
    active = true;
    button.setAttribute("aria-disabled", "true");
    try {
      await caches.delete(spec.cache);
      say("Not saved. Activate Offline to keep the runtime.", "neutral");
    } catch (error) {
      say("Could not remove the saved runtime. Activate Offline to retry.", "ready");
    } finally {
      active = false;
      button.removeAttribute("aria-disabled");
    }
  }

  async function refresh() {
    if (active) return;
    initiated = false;
    const wasReady = ["ready", "unavailable"].includes(button.dataset.state);
    active = true;
    button.setAttribute("aria-disabled", "true");
    say("Checking saved runtime files…", "busy");
    try {
      if (await kept()) say("Kept offline. Activate to remove the saved runtime.", "ready");
      else if (wasReady) say("Saved runtime files are missing. Activate Offline to repair.", "unavailable");
      else say("Not saved. Activate Offline to keep the runtime.", "neutral");
    } catch (error) {
      say("Could not verify saved files. Activate Offline to retry.", "unavailable");
    } finally {
      active = false;
      button.removeAttribute("aria-disabled");
    }
  }

  button.addEventListener("click", () => {
    if (!active) { initiated = true; return button.dataset.state === "ready" ? forget() : keep(); }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") refresh();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { initiated = false; feedback.hidden = true; }
  });
  button.hidden = false;   // it does nothing without this script, so it is not there without it
  refresh();
});
</script>"""

#: The control's script with what it needs to fetch filled in.
OFFLINE_SCRIPT = OFFLINE.replace("__SPEC__", json.dumps(offline_manifest()))

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — Sizing and TCO</title>
<link rel="icon" href="favicon.svg" type="image/svg+xml">
{headlinks}
<style>{css}</style>
{boot}
{theme}
{text}
{menu}
{offline}
</head>
<body>
<a class="skip" href="#main">Skip to the chapter</a>
<header class="top">
  <a class="brand" href="index.html">Sizing and TCO</a>
  <button id="find-open" class="find" type="button" hidden aria-label="Search the book"><svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><circle cx="6.8" cy="6.8" r="4.6" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M10.3 10.3 14 14" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg><span>Search</span> <kbd>/</kbd></button>
  <button id="offline" class="offline" type="button" hidden data-state="neutral"
          aria-describedby="offline-status" title="Fetch the Python runtime now, so the models run with no network">
    <span class="offline-visual" aria-hidden="true">
      <svg viewBox="0 0 24 24" width="24" height="24" focusable="false"><path d="M12 2v13m0 0 5-5m-5 5-5-5M3 15v6h18v-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
      <span class="offline-badge">
        <svg viewBox="0 0 24 24" width="11" height="11" focusable="false">
          <path data-symbol="ready" d="m5 12 4 4 10-10" fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
          <path data-symbol="busy" d="M12 2a10 10 0 1 0 10 10h-4a6 6 0 1 1-6-6z" fill="currentColor"/>
          <path data-symbol="neutral" d="M5 10h14v4H5z" fill="currentColor"/>
          <path data-symbol="unavailable" d="M10 3h4v12h-4zm0 15h4v4h-4z" fill="currentColor"/>
        </svg>
      </span>
    </span>
    <span class="offline-label">Offline</span>
  </button>
  <span id="offline-status" class="offline-sr" role="status" aria-label="Offline status">Not saved</span>
  <span id="offline-feedback" aria-hidden="true" hidden></span>
  {text_button}
  {theme_button}
  <button id="outline" type="button" aria-label="On this page" aria-controls="toc" hidden
          title="Show or hide this page’s outline"><svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><rect x="1.5" y="2.7" width="13" height="10.6" rx="1.3" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M10.7 2.7v10.6" stroke="currentColor" stroke-width="1.4"/></svg></button>
  <button id="menu" type="button" aria-label="Chapters" aria-controls="nav"
          title="Show or hide the chapter list">☰</button>
</header>
<div class="shell">
  <nav id="nav" class="nav" aria-label="Chapters">{nav}</nav>
  <main id="main" tabindex="-1">
{body}
{turn}
{colophon}
  </main>
  <aside id="toc" class="toc" aria-label="On this page">{toc}</aside>
</div>
<dialog id="find" aria-label="Search the book">
  <input id="find-q" type="search" placeholder="Search the book…" autocomplete="off"
         autocorrect="off" spellcheck="false">
  <div id="find-results"></div>
</dialog>
{search}
</body>
</html>
"""

CSS = """
/* The figures in this book are drawn by `bench/diagrams.py`: blue-grey, with four accents that
   each mean something. The page borrows that palette so a diagram sits on the page rather than
   on top of it. Prose is a serif and every piece of furniture is a sans, which is what keeps a
   bold lead-in inside a paragraph from reading as a heading. */
:root {
  color-scheme: light dark;
  /* Three greys, each one readable on the page, the panel and a code block. `--faint`
     was a pale #8da2ac, which is 2.4:1 against the paper -- under the 4.5:1 a reader
     needs for text this size, and it carries every table's headings. Darkening it alone
     would have landed it on top of `--muted`, so all three moved and kept their order. */
  --ink: #263238; --muted: #41555e; --faint: #5a707b;
  --edge: #dfe5e8; --rule: #c4d0d6;
  --bg: #fdfdfc; --panel: #f2f6f7; --code: #f0f4f6; --raise: rgba(38,50,56,.06);
  --accent: #35648f; --on-accent: #ffffff; --wash: rgba(53,100,143,.09);
  --warn: #c8791a; --stop: #b3413a; --go: #2e7d32;
  --shade: rgba(38,50,56,.22);
  --measure: 36rem;
  /* The two rails, which grow with the window rather than stepping at one width. A chapter
     list that wraps 16 of its 39 entries is hard to scan, and the room to fix it appears
     gradually: the middle column stops needing every pixel once the window passes 1440, which
     is where an embedded model still clears the 861px its own layout needs to put the inputs
     beside the graph. A single step at 96rem gave a 1512 laptop nothing, and 1512 is the
     commonest width there is. The ramp starts a rem later than the arithmetic allows, because
     `100vw` counts a classic scrollbar the layout does not have.

     The chapter list takes four fifths of what is going, because it is the one that wraps;
     the outline wanted 4px more than its 14rem and gets 16.

     Past that the reading column is at its full width and has no use for another pixel, so a
     second ramp gives the rails the rest before the margins get any. The outline takes most of
     it: since it lists every subsection its entries are the longest on the page, and at 240px
     a heading of ten words wrapped onto four lines beside a band of empty margin. */
  /* The unit the page's widths are laid out in: the reader's text size, but never less than
     16px. `rem` alone follows a reader's browser font setting down as well as up, while the
     prose is set in px and does not, so a Firefox set to 10px text drew both rails, the middle
     column and the page's own cap at ten sixteenths of their size around a chapter that had not
     moved -- 225px and 210px rails wrapping half their entries beside 500px of empty margin,
     and a 720px cap under a model that needs 861px. Larger text still widens the layout, which
     is what the caps below are for. */
  --u: max(1rem, 16px);
  --rails: clamp(0px, (100vw - var(--u) * 91) * 0.8, var(--u) * 5);
  --spare: clamp(0px, 100vw - var(--u) * 97.25, var(--u) * 7.5);
  /* Capped in px, and the cap is what each rail reaches at default text on the widest window
     -- 17rem + 5rem*0.8 + 7.5rem*0.2 and 14rem + 5rem*0.2 + 7.5rem*0.8, which are 360px and
     336px. So nothing moves for a reader on browser
     defaults at any width, and the cap bites only when the reader's own text is larger.

     It has to bite, because `rem` means two things here. In these declarations it is the
     reader's text; in the `@media` rules that decide whether a rail is *shown* at all, the
     spec fixes it at 16px whatever the reader has done. So at 24px text the layout decided
     there was room for both rails at 1152px and then drew them half as wide again: 744px of a
     1440px window, the chapter down to 696px, the code down to 65 of its 100 columns, and an
     embedded model at 581px against the 860px its own layout needs. */
  --nav: min(calc(var(--u) * 17 + var(--rails) * 0.8 + var(--spare) * 0.2), 360px);
  --toc: min(calc(var(--u) * 14 + var(--rails) * 0.2 + var(--spare) * 0.8), 336px);
  --top: 3.1rem;
  --chrome: -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif;
  --text: Charter, "Bitstream Charter", "Sitka Text", Cambria, Georgia, serif;
  --mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, "DejaVu Sans Mono", monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --ink: #dde4e8; --muted: #a7b8c1; --faint: #83949d;
    --edge: #2b363c; --rule: #3d4b53;
    --bg: #14191c; --panel: #1b2327; --code: #1b2327; --raise: rgba(0,0,0,.4);
    --accent: #7fb2dd; --on-accent: #10171b; --wash: rgba(127,178,221,.14);
    --warn: #e0a34e; --stop: #e8756c; --go: #81c784;
    --shade: rgba(0,0,0,.55);
  }
}

* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
@media (prefers-reduced-motion: reduce) { html { scroll-behavior: auto; } }
/* The measure counted in characters rather than root-font units. The prose is sized in px and
   the column was in rem, so the two moved apart the moment a reader's text rendered at a size
   the root font did not know about -- a minimum-font-size floor, an accessibility text size, a
   user stylesheet. The column stayed at 576px while the line fell from 78 characters to 40.

   Registering it as a <length> is what makes it usable by more than the paragraphs. An ordinary
   custom property holding `64ch` is substituted as those three characters and resolved against
   whichever element uses it, so a heading would read it in the heading's own font and come out
   a different width from the text beneath it. Registered, it is computed once here -- where the
   font is the prose font -- and inherits as pixels, so every block in the chapter shares one
   column and one left edge. Shipping it unregistered is what indented every heading on the page.

   `initial-value` has to be computationally independent -- no `ch`, no `rem` -- so it is the
   738px that 82ch comes to at 18px Charter. A browser without @property gets the same column,
   fixed rather than following the reader's text. */
@property --prose { syntax: "<length>"; inherits: true; initial-value: 738px; }
@property --rails { syntax: "<length>"; inherits: true; initial-value: 0px; }
@property --spare { syntax: "<length>"; inherits: true; initial-value: 0px; }
@property --nav { syntax: "<length>"; inherits: true; initial-value: 272px; }
@property --toc { syntax: "<length>"; inherits: true; initial-value: 224px; }

/* The reading text, and the only thing the header's size control moves. The rails, the
   breakpoints and the page padding are all in `rem` and stay where they are: scaling the root
   instead would widen both rails and *narrow* the chapter, so pressing `larger` would make the
   book smaller. `--prose` is `82ch` of this font, so the reading column follows on its own. */
body { margin: 0; background: var(--bg); color: var(--ink);
       font: var(--reading, 18px)/1.62 var(--text); text-rendering: optimizeLegibility;
       -webkit-font-smoothing: antialiased; --prose: 82ch; }
a { color: var(--accent); text-decoration-thickness: from-font; text-underline-offset: 2px; }
/* A cross-reference is a link the reader steps over 259 times. Underlining every one of them
   would turn the prose into a rash, so it keeps the italic it has on paper and takes a rule
   only when the reader is pointing at it. */
a.xref { font-style: italic; text-decoration: none; }
a.xref:hover { text-decoration: underline; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 2px; }
.skip { position: absolute; left: -9999px; }
.skip:focus { left: .6rem; top: .5rem; z-index: 20; background: var(--bg); padding: .4rem .7rem;
              border: 1px solid var(--accent); border-radius: 4px; font-family: var(--chrome); }

/* Header */
.top { display: flex; align-items: center; gap: 12px; height: var(--top); padding: 0 1rem;
       border-bottom: 1px solid var(--edge); position: sticky; top: 0; z-index: 5;
       background: color-mix(in srgb, var(--bg) 97%, transparent);
       backdrop-filter: saturate(1.6) blur(8px); }
.brand { font-family: var(--chrome); font-weight: 600; font-size: 15px; letter-spacing: -.01em;
         text-decoration: none; color: var(--ink); line-height: 1.1; min-width: 0; }
/* The controls keep their size and the title takes what is left. Shrinking all of them together
   squeezed the title to three lines taller than the bar, and still pushed the menu button past
   the right edge of a 320px screen, so every page scrolled sideways. */
.top > :not(.brand) { flex-shrink: 0; }
@media (max-width: 26rem) {
  .top { gap: 6px; padding: 0 .75rem; }
  .brand { font-size: 14px; }
  .find :is(kbd, span) { display: none; }   /* the icon says it; a phone has no key to press */
  .find { padding: .45rem .5rem; }
}
/* Three controls in the header are written `hidden` and revealed by the script that makes them
   work. Saying so in the markup was not enough: `display` on a class beats the browser's own
   rule for the attribute, so all three showed with scripts off and did nothing when pressed. */
[hidden] { display: none !important; }
:is(#menu, #outline) { font: 16px/1 var(--chrome); background: none; color: var(--muted);
        border: 1px solid var(--edge); border-radius: 5px; cursor: pointer; padding: .4rem .6rem; }
:is(#menu, #outline):hover { border-color: var(--accent); color: var(--accent); }
#outline { display: flex; align-items: center; padding: .45rem .55rem; }

/* Search. The control is hidden in the markup and shown by the script, because without the
   script it does nothing at all. */
.find { margin-left: auto; display: flex; align-items: center; gap: .5rem;
        font: 13.5px/1 var(--chrome); color: var(--muted); background: var(--panel);
        border: 1px solid var(--edge); border-radius: 6px; padding: .45rem .7rem;
        cursor: pointer; }
.find:hover { border-color: var(--accent); color: var(--accent); }
.find kbd { font: 11px/1 var(--mono); border: 1px solid var(--edge); border-radius: 3px;
            padding: .15rem .3rem; background: var(--bg); color: var(--faint); }
/* The provenance marks, drawn rather than typeset: a full, a half and an empty circle of one
   size, whatever fonts the device has. The glyph stays in the span, invisible, for a screen
   reader and for copy-and-paste; on paper it is shown instead, because a printer may drop
   backgrounds. */
.mark { display: inline-block; width: .66em; height: .66em; border-radius: 50%;
        border: 1.5px solid var(--ink); box-sizing: border-box; position: relative;
        vertical-align: -.02em; color: transparent; overflow: hidden; }
.mark::before { content: ""; position: absolute; inset: 0; print-color-adjust: exact; }
.mark[data-mark="fact"]::before { background: var(--ink); }
.mark[data-mark="vendor_claim"]::before { background: linear-gradient(90deg, var(--ink) 50%, transparent 50%); }
@media print {
  .mark { width: auto; height: auto; border: 0; color: var(--ink); overflow: visible; }
  .mark::before { display: none; }
}
/* The existing Offline action keeps a stable single-line label and a Pico-style badge. */
.offline { display: inline-flex; align-items: center; gap: 8px; font: 14px/1 var(--chrome);
           color: var(--muted); background: transparent; border: 0; white-space: nowrap;
           border-radius: 6px; padding: 4px 8px; min-height: 48px; min-width: 48px; cursor: pointer; }
.offline:hover { background: var(--panel); color: var(--ink); }
.offline[aria-disabled="true"] { cursor: progress; }
.offline-visual { position: relative; width: 24px; height: 24px; display: inline-flex; flex: none; }
.offline-badge { position: absolute; right: -5px; bottom: -3px; width: 15px; height: 15px;
                 display: grid; place-items: center; border: 2px solid var(--bg);
                 box-sizing: border-box; border-radius: 50%; color: white; }
.offline[data-state="ready"] .offline-badge { background: #176b5b; }
.offline[data-state="busy"] .offline-badge { background: #175cd3; }
.offline[data-state="neutral"] .offline-badge { background: #52616b; }
.offline[data-state="unavailable"] .offline-badge { background: #b42318; }
.offline-badge [data-symbol] { display: none; }
.offline[data-state="ready"] [data-symbol="ready"],
.offline[data-state="busy"] [data-symbol="busy"],
.offline[data-state="neutral"] [data-symbol="neutral"],
.offline[data-state="unavailable"] [data-symbol="unavailable"] { display: initial; }
@media (prefers-reduced-motion:no-preference) {
  .offline[data-state="busy"] .offline-badge svg { animation: status-spin 1s linear infinite; }
}
@keyframes status-spin { to { transform: rotate(360deg); } }
@media (forced-colors:active) {
  .offline .offline-badge { background: Canvas !important; color: ButtonText; border-color: ButtonText; }
}
.offline-sr { position: absolute; width: 1px; height: 1px; overflow: hidden;
              clip-path: inset(50%); white-space: nowrap; }
#offline-feedback { position: absolute; right: .75rem; top: 100%; z-index: 6;
                    max-width: min(24rem, calc(100vw - 1.5rem)); box-sizing: border-box;
                    padding: .5rem .75rem; border: 1px solid var(--edge); border-radius: 6px;
                    font: 14px/1.4 var(--chrome); color: var(--ink); background: var(--panel); }
@media (max-width: 33rem) {
  :root { --top: 5.6rem; }
  .top { flex-wrap: wrap; gap: 0 6px; padding-block: 3px; align-content: center; }
  .top .brand { flex-basis: 100%; margin-bottom: 3px; }
  .offline { padding-inline: 4px; gap: 6px; }
}
/* The text size control, beside those two. */
.text-size { display: flex; align-items: center; gap: .45rem; font: 13.5px/1 var(--chrome);
             color: var(--muted); background: var(--panel); border: 1px solid var(--edge);
             border-radius: 6px; padding: .45rem .7rem; cursor: pointer; }
.text-size:hover { border-color: var(--accent); color: var(--accent); }
.text-size svg { flex: none; }
@media (max-width: 52rem) { .text-size span { display: none; }
                            .text-size { padding: .45rem .5rem; } }
/* The light/dark control, beside it. */
.theme { display: flex; align-items: center; gap: .45rem; font: 13.5px/1 var(--chrome);
         color: var(--muted); background: var(--panel); border: 1px solid var(--edge);
         border-radius: 6px; padding: .45rem .7rem; cursor: pointer; }
.theme:hover { border-color: var(--accent); color: var(--accent); }
.theme svg { display: none; }
.theme[data-state="system"] .t-system,
.theme[data-state="light"] .t-light,
.theme[data-state="dark"] .t-dark { display: block; }
@media (max-width: 46rem) { .theme span { display: none; } .theme { padding: .45rem .5rem; } }
dialog#find { width: min(46rem, calc(100vw - 2rem)); max-height: min(34rem, calc(100vh - 5rem));
              padding: 0; border: 1px solid var(--rule); border-radius: 10px; overflow: hidden;
              background: var(--bg); color: var(--ink); margin-top: 8vh;
              box-shadow: 0 16px 48px rgba(0,0,0,.22); }
dialog#find::backdrop { background: rgba(20,25,28,.44); backdrop-filter: blur(2px); }
#find-q { width: 100%; font: 17px/1.4 var(--chrome); color: var(--ink); background: var(--bg);
          border: 0; border-bottom: 1px solid var(--edge); padding: .9rem 1.1rem; }
#find-q:focus { outline: none; }
#find-results { overflow-y: auto; max-height: calc(min(34rem, 100vh - 5rem) - 3.6rem);
                padding: .4rem; }
.find-note { font: 14px/1.5 var(--chrome); color: var(--faint); margin: .6rem .8rem; }
a.hit { display: block; text-decoration: none; color: inherit; padding: .55rem .75rem;
        border-radius: 6px; }
a.hit.on, a.hit:hover { background: var(--wash); }
a.hit .where { font: 13px/1.4 var(--chrome); color: var(--muted); }
a.hit .where strong { color: var(--ink); font-weight: 600; }
a.hit .excerpt { font: 13.5px/1.5 var(--text); color: var(--muted); margin-top: .15rem;
                 display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
                 overflow: hidden; }
mark { background: var(--wash); color: inherit; border-radius: 2px; padding: 0 .1em;
       font-weight: 600; }

/* Frame */
.shell { display: grid; grid-template-columns: minmax(0, 1fr); max-width: calc(var(--u) * 126);
         margin-inline: auto; }
/* Hidden until there is room, and declared before the rules that show them so that those win
   by order rather than by !important. Below the first breakpoint the chapter list opens over
   the page from the ☰ button. */
.nav, .toc { display: none; font: 14px/1.45 var(--chrome); padding: 1.4rem 1rem 3rem; }
.nav.open { display: block; scroll-margin-top: var(--top); }
/* Two steps, not one. A column of 41rem needs 58rem beside the navigation and 72rem beside both
   sidebars, and a single breakpoint at the larger of those left a 1024px tablet with no
   navigation and a third of its width empty. */
@media (min-width: 58rem) {
  /* The middle column is the widest thing a chapter holds -- a model at 84rem -- and the group
     of columns is what centres. `1fr` instead would make it whatever the window has left, which
     is a column sized by the screen rather than by the book. */
  .shell { grid-template-columns: var(--nav) minmax(0, calc(var(--u) * 72 + var(--u) * 5));
           justify-content: center; }
  .nav { display: block; position: sticky; top: var(--top);
         max-height: calc(100vh - var(--top)); overflow-y: auto;
         overscroll-behavior: contain; }
  html.nav-closed .shell { grid-template-columns: minmax(0, calc(var(--u) * 72 + var(--u) * 5)); }
  html.nav-closed .nav { display: none; }
}
/* Two rails, and a reader reading a wide graph wants neither. Each has a button of its own, so
   the chapter takes back 272px, 224px, or both -- and with both away the shell's own cap goes
   too, because at that point the reader has asked for the window. */
@media (min-width: 72rem) {
  .shell { grid-template-columns: var(--nav) minmax(0, calc(var(--u) * 72 + var(--u) * 5)) var(--toc); }
  html.nav-closed .shell { grid-template-columns: minmax(0, calc(var(--u) * 72 + var(--u) * 5)) var(--toc); }
  html.toc-closed .shell, html.toc-cramped .shell {
    grid-template-columns: var(--nav) minmax(0, calc(var(--u) * 72 + var(--u) * 5)); }
  html.nav-closed.toc-closed .shell, html.nav-closed.toc-cramped .shell {
    grid-template-columns: minmax(0, calc(var(--u) * 72 + var(--u) * 5)); max-width: none; }
  .toc { display: block; position: sticky; top: var(--top);
         max-height: calc(100vh - var(--top)); overflow-y: auto;
         overscroll-behavior: contain; }
  html.toc-closed .toc, html.toc-cramped .toc { display: none; }
}

.nav { border-right: 1px solid var(--edge); }
.toc { border-left: 1px solid var(--edge); }
.nav .part, .toc .part { font-size: 11.5px; font-weight: 600; letter-spacing: .08em;
                         text-transform: uppercase; color: var(--faint);
                         margin: 1.5rem 0 .45rem; }
.nav .part:first-child, .toc .part { margin-top: 0; }
.nav .part a { color: inherit; text-decoration: none; }
.nav ul, .toc ul { list-style: none; margin: 0; padding: 0; }
.nav a, .toc a { display: block; text-decoration: none; color: var(--muted);
                 border-radius: 4px; }
/* A hanging indent: an entry that wraps keeps its second line in from its first, so it reads as
   one entry and not two. */
.nav a { padding: .28rem .5rem .28rem calc(.7rem + .9em); text-indent: -.9em;
         border-left: 2px solid transparent; margin-left: -.2rem; }
.nav a:hover, .toc a:hover { color: var(--ink); background: var(--panel); }
.nav a.here { color: var(--accent); font-weight: 600; border-left-color: var(--accent);
              background: var(--wash); }
.toc a { padding: .26rem .45rem .26rem calc(.45rem + .9em); text-indent: -.9em; }
.toc .d3 a { padding-left: calc(1.2rem + .9em); font-size: 13.5px; }

/* Prose */
/* Centred, because the slack has to go somewhere and all of it on the right reads as a mistake.
   Below the first breakpoint this cap is the whole of the layout; above it, the rule below
   hands the cap to each child instead, so a figure can be wider than a paragraph. */
main { padding: 1rem clamp(1rem, 4vw, 2.6rem) 6rem;
       max-width: calc(max(var(--measure), var(--prose)) + 5rem);
       min-width: 0; width: 100%; margin-inline: auto; }
/* Above the first breakpoint the measure belongs to each thing in the chapter rather than to
   the column holding them, so the line length is the same at every width -- prose, headings
   and notes keep it and stay centred -- while what a reader came for spreads into whatever
   room there is. This used to apply only with the chapter list closed, which left a model
   573px wide on a 1512px laptop, under the 860px its own layout needs to put the inputs
   beside the graph, with 452px of the window empty.

   Addressed by the id rather than the element, because almost every child of the chapter sets
   its own horizontal margins -- `p`, every heading, `.admonition`, `.editable-block`, the
   turn -- and at equal specificity the later rule wins, which stacked the whole page against
   the left of its column. The rules also sit here, after the cap they undo, because a media
   query adds no specificity of its own.

   Two widths, each what its content needs, centred on the same middle. Prose takes 82ch, which
   renders 101 characters a line in Charter -- counted per rendered line, last lines excluded,
   over six paragraphs. The old 64ch gave 78, and `ch` is the width of a zero rather than of a
   character, so neither number is the one in the declaration. A hundred characters is long by
   the convention print settled on and readable on a screen at this size and leading, which is
   what the column is for.

   Everything that cannot fit in that takes one wider column of 72rem. One, not two: a chapter
   with three left edges -- prose, then code, then a model further out than either -- reads as
   three columns stacked rather than one. A block of code, a table or a file is text, read line
   by line beside the paragraph that introduces it, so it keeps the prose's edges; it takes the
   wide column only when it would be cut off in the narrow one, which the page measures (the
   `wide` class, set in EXPAND). A model always takes it. 72rem is the smallest number that serves both of its
   tenants. Below 1100px the model viewer puts its detail panel under the graph instead of
   beside it, and the book's own code lines stop at 100 columns, whose widest block wants 942px
   -- at the prose column, 121 blocks over 33 pages were cut off mid-word and the bar above them
   wrapped onto two lines. 1152px clears the first by 52 and the second by 210.

   Nothing goes wider in the flow; what still does not fit says so and takes the window on a
   button. */
@media (min-width: 58rem) {
  #main { max-width: none; }
  #main > * { max-width: max(var(--measure), var(--prose)); margin-inline: auto; }
  /* Floored at the prose, not set above it. The wide column is in rem because what it sizes is
     drawn in pixels -- a model's own layout, the book's hundred-column lines -- and that does
     not grow when a reader's text does. The prose does, so at large text it overtook the column
     and a problem's stub sat narrower than the paragraph introducing it. The column is only
     ever an exception for being *wider*. */
  #main > :is(figure:has(> iframe), .wide, .wide-block, .problem:has(.wide)) {
    max-width: min(100%, max(var(--u) * 72, var(--prose))); }
  #main > figure > figcaption { margin-inline: auto; }
  /* A table is as wide as its content, so centring it gave every narrow table an edge of its
     own. It starts where its column starts: the prose's, or the wide one. */
  #main > table { margin-right: auto;
    margin-left: calc((100% - min(100%, max(var(--measure), var(--prose)))) / 2); }
  #main > table.wide {
    margin-left: calc((100% - min(100%, max(var(--u) * 72, var(--prose)))) / 2); }
}
main :is(h1, h2, h3, h4) { font-family: var(--chrome); letter-spacing: -.012em;
                           scroll-margin-top: calc(var(--top) + 1rem); }
/* Headings in `em`, which here is the reading text, not `rem`: the reading text is set in px and
   moves only with the header's size control, so at a 10px root a heading in rem came out smaller
   than the paragraph under it. */
h1 { font-size: clamp(1.4em, 5.4vw, 1.78em); font-weight: 700; line-height: 1.18;
     margin: 1.6rem 0 1.4rem; }
.builds-on { margin: -.9rem 0 1.4rem; font: 14px/1.5 var(--chrome); color: var(--muted); }
a.term { color: inherit; text-decoration: underline dotted var(--muted); text-underline-offset: .18em; }
a.term:hover { color: var(--accent); text-decoration-color: var(--accent); }
h2 { font-size: 1.2em; font-weight: 650; line-height: 1.25; margin: 2.5rem 0 .9rem;
     padding-top: 1.1rem; border-top: 1px solid var(--edge); }
h3 { font-size: 1.07em; font-weight: 700; line-height: 1.3; margin: 1.9rem 0 .6rem; }
h4 { font-size: .85em; font-weight: 600; color: var(--muted); margin: 1.6rem 0 .4rem; }
p, li { max-width: max(var(--measure), var(--prose)); }
p { margin: 0 0 1.05rem; }
ul, ol { padding-left: 1.4rem; }
li { margin-bottom: .35rem; }
blockquote { margin: 1.4rem 0; padding: .1rem 0 .1rem 1.1rem;
             border-left: 2px solid var(--rule); color: var(--muted); }
hr { border: 0; border-top: 1px solid var(--edge); margin: 2.4rem 0; }

/* Code */
code, pre, kbd { font-family: var(--mono); }
code { font-size: .85em; background: var(--code); padding: .08em .3em; border-radius: 3px;
       overflow-wrap: break-word; }   /* a test path is one long token, and phones are narrow */
pre { font-size: calc(var(--reading, 18px) * 0.75); line-height: 1.55; background: var(--code); color: var(--ink);
      padding: .85rem 1rem; border-radius: 6px; border: 1px solid var(--edge);
      margin: 1.3rem 0; white-space: pre; overflow-x: auto; overscroll-behavior-x: contain; }
pre code { background: none; border: 0; padding: 0; font-size: inherit; }

/* Tables are data, not prose, so they take the furniture face and lining figures. */
table { display: block; width: max-content; max-width: 100%; overflow-x: auto;
        overscroll-behavior-x: contain; border-collapse: collapse; margin: 1.3rem 0;
        font: 14.5px/1.45 var(--chrome); font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: .42rem .7rem; border-bottom: 1px solid var(--edge);
         vertical-align: top; }
/* MyST writes bare rows, with no `thead` for a header-row selector to hang off. */
th { font-size: 11.5px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase;
     color: var(--faint); border-bottom: 1px solid var(--rule); padding-bottom: .3rem; }
tr:last-child td { border-bottom: 1px solid var(--rule); }
/* A cell that holds a sentence (bench/render.py marks it). Closed, it keeps a readable width and
   the table scrolls sideways, instead of the column shrinking to a word a line; expanded, it
   wraps at a line length a reader can follow, instead of running the width of the screen twice. */
.prose-cell { min-width: min(15rem, 70vw); max-width: min(34rem, 85vw); }
/* A table or a code block wider than the screen scrolls sideways, and on a phone nothing said
   so: ch02's Claim column, the one its prose sends the reader to, sat out of sight with no sign
   it was there. A shade at each edge that has more beyond it says so, and goes when the reader
   reaches the end. The covers scroll with the content and the shades do not, which is the whole
   mechanism; `--behind` is whatever colour the box sits on. */
table, pre:not(.editable) {
  --behind: var(--bg);
  background:
    linear-gradient(to right, var(--behind) 30%, transparent) left / 2.2rem 100% no-repeat local,
    linear-gradient(to left, var(--behind) 30%, transparent) right / 2.2rem 100% no-repeat local,
    radial-gradient(farthest-side at 0 50%, var(--shade), transparent) left / .8rem 100% no-repeat scroll,
    radial-gradient(farthest-side at 100% 50%, var(--shade), transparent) right / .8rem 100% no-repeat scroll,
    var(--behind);
}
pre:not(.editable) { --behind: var(--code); }
.admonition table { --behind: var(--panel); }

/* Pictures */
figure { margin: 1.8rem 0; }
figcaption { font: 14px/1.45 var(--chrome); color: var(--muted); margin-top: .5rem;
             max-width: var(--measure); }
img, svg { max-width: 100%; height: auto; }
figure img { background: #fff; border-radius: 4px; }
.admonition { border: 1px solid var(--edge); border-left: 3px solid var(--rule); border-radius: 6px;
              padding: .8rem 1rem; margin: 1.5rem 0; background: var(--panel); font-size: .94em; }
.admonition > :last-child { margin-bottom: 0; }
.admonition-title { font: 600 13px/1.4 var(--chrome); letter-spacing: .04em;
                    text-transform: uppercase; color: var(--muted); margin: 0 0 .4rem; }
.admonition.note { border-left-color: var(--accent); position: relative; padding-left: 3.2rem; }
/* The box icons are drawn here, as masks painted in the accent. They were a web font's
   ligatures, and wherever the font did not arrive -- offline, which this site promises to work,
   or behind a filter -- the box showed the ligature's name, "info", in large blue type. */
:is(.admonition.note, .definition, .takeaways, .example)::before {
  content: ""; position: absolute; left: .8rem; top: .85rem; width: 1.45rem; height: 1.45rem;
  background: var(--accent); -webkit-mask: var(--icon) center / contain no-repeat;
  mask: var(--icon) center / contain no-repeat; }
.admonition.note { --icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='9' fill='none' stroke='black' stroke-width='2'/%3E%3Crect x='11' y='10' width='2' height='7' fill='black'/%3E%3Crect x='11' y='6.5' width='2' height='2' fill='black'/%3E%3C/svg%3E"); }
.definition { --icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath d='M3 5.5c3-1.2 6-1 9 1 3-2 6-2.2 9-1v13.5c-3-1.2-6-1-9 1-3-2-6-2.2-9-1z' fill='none' stroke='black' stroke-width='1.8' stroke-linejoin='round'/%3E%3Cpath d='M12 6.5v13.5' stroke='black' stroke-width='1.8'/%3E%3C/svg%3E"); }
.takeaways { --icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath d='M9.5 18h5M10.5 21h3M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z' fill='none' stroke='black' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E"); }
.example { --icon: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Ccircle cx='12' cy='12' r='9' fill='none' stroke='black' stroke-width='1.8'/%3E%3Cpath d='M15.8 8.2 13.5 13.5 8.2 15.8l2.3-5.3z' fill='black'/%3E%3C/svg%3E"); }
/* The growth explorer (ch02): generated by bench/tables.py, driven by
   sizing/viewer/growth-explorer.js, drawn in the page's own colours so it follows the theme. */
.explorer { border: 1px solid var(--edge); border-radius: 8px; background: var(--panel);
  padding: 1rem 1rem .9rem; margin: 1.5rem 0; font: 14px/1.45 var(--chrome); color: var(--ink); }
.explorer .ge-title { font: 600 13px/1.4 var(--chrome); letter-spacing: .04em;
  text-transform: uppercase; color: var(--muted); margin: 0 0 .7rem; }
.explorer .ge-controls { display: grid; grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr));
  gap: .6rem 1.4rem; margin-bottom: .7rem; }
.explorer .ge-control label { display: grid; grid-template-columns: 1fr auto; gap: .35rem .5rem;
  font-weight: 600; }
.explorer .ge-control output { font-variant-numeric: tabular-nums; color: var(--accent); }
.explorer .ge-control input { grid-column: 1 / -1; width: 100%; accent-color: var(--accent);
  margin: 0; }
.explorer .ge-control small { display: block; color: var(--faint); margin-top: .1rem; }
.explorer .ge-chain { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 1.2rem; margin: .4rem 0 .9rem; }
.explorer .ge-chain div { background: var(--bg); border: 1px solid var(--edge);
  border-radius: 8px; padding: .5rem .6rem; position: relative; }
.explorer .ge-chain div + div::before { content: "→"; position: absolute; left: -1.05rem;
  top: 50%; transform: translateY(-50%); color: var(--accent); font-weight: 700; }
.explorer .ge-chain small { display: block; font: 11px/1.3 var(--mono); color: var(--faint);
  word-break: keep-all; }
.explorer .ge-chain b { display: block; font: 700 1.35rem/1.25 var(--chrome);
  font-variant-numeric: tabular-nums; margin: .1rem 0; }
.explorer .ge-chain b sup { font-size: .62em; }
.explorer .ge-chain span { display: block; font-size: 12px; color: var(--muted); }
.explorer .ge-chain .count { border: 2px solid var(--accent); }
.explorer .ge-chain .count b, .explorer .ge-chain .power b sup { color: var(--accent); }
.explorer .ge-chart { width: 100%; height: 246px; display: block; }
.explorer .ge-chart text { font-family: var(--chrome); fill: var(--ink); }
.explorer .ge-chart .axis { stroke: var(--rule); }
.explorer .ge-chart .bar { fill: var(--accent); }
.explorer .ge-chart .bar.start { fill: var(--faint); }
.explorer .ge-chart .value { font-size: 12px; font-variant-numeric: tabular-nums; }
.explorer .ge-chart .year { font-size: 11px; fill: var(--muted); }
.explorer .ge-chart .step rect { fill: var(--bg); stroke: var(--accent); }
.explorer .ge-chart .step text { font-size: 10.5px; fill: var(--accent); }
.explorer .ge-chart .rise { font-size: 10.5px; fill: var(--muted); }
.explorer .ge-chart .adding { stroke: var(--ink); stroke-width: 2; stroke-dasharray: 4 3; }
.explorer .ge-caption { font-size: 12.5px; color: var(--muted); margin: .1rem 0 .4rem; }
.explorer .ge-linear { margin-top: .6rem; border-top: 1px solid var(--edge); padding-top: .5rem; }
.explorer .ge-linear > summary { cursor: pointer; font-weight: 600; color: var(--accent); }
.explorer .ge-linear p { margin: .4rem 0; }
.explorer .ge-lines { display: grid; gap: .15rem; margin: .5rem 0 .2rem; }
.explorer .ge-lines div { display: flex; flex-wrap: wrap; align-items: baseline;
  gap: .2rem .7rem; }
.explorer .ge-lines .tag { font: 600 12px/1.3 var(--chrome); text-transform: uppercase;
  letter-spacing: .04em; color: var(--muted); min-width: 7.5rem; }
.explorer .ge-lines .line { font: 1.02rem/1.3 var(--mono); }
/* The label grid (ch02), driven by sizing/viewer/label-grid.js: one square per series. The
   front grid in the data blue, the copies an accidental label makes in a paler tint behind it. */
.explorer .lg-chart { width: 100%; height: 190px; display: block; }
.explorer .lg-chart .cell { fill: var(--bg); stroke: var(--accent); stroke-width: 1.6; }
.explorer .lg-chart .cell.copy { fill: var(--panel); stroke: var(--faint); stroke-width: 1.2; stroke-dasharray: 3 2; }
.explorer .lg-chart .axis { font: 11px var(--mono); fill: var(--muted); }
.explorer .lg-sum { font: 600 1rem/1.4 var(--mono); margin: .3rem 0 .2rem; }
/* The shapes calculator (ch04), driven by sizing/viewer/growth-shapes.js. One colour and one line
   style per shape, and every line labelled at its end, so no shape is told apart by colour alone:
   compound in the book's data blue, linear dashed in ink as ch02 draws adding, levelling in the
   second-series amber. */
.explorer.shapes { --compound: var(--accent); --linear: var(--ink); --levelling: var(--warn); }
.explorer .gs-picks { display: flex; flex-wrap: wrap; gap: .3rem 1.1rem; margin: .1rem 0 .4rem; }
.explorer .gs-pick { display: inline-flex; align-items: center; gap: .4rem; cursor: pointer;
  font-weight: 600; }
.explorer .gs-key { display: inline-block; width: 1.4rem; border-top: 2.5px solid; }
.explorer .compound .gs-key { border-color: var(--compound); }
.explorer .linear .gs-key { border-color: var(--linear); border-top-style: dashed; }
.explorer .levelling .gs-key { border-color: var(--levelling); }
.explorer .gs-plot { position: relative; }
.explorer .gs-chart { width: 100%; height: 260px; display: block; touch-action: pan-y; }
.explorer .gs-chart text { font-family: var(--chrome); fill: var(--ink); }
.explorer .gs-chart .grid { stroke: var(--edge); }
.explorer .gs-chart .tick { font-size: 11px; fill: var(--muted); font-variant-numeric: tabular-nums; }
.explorer .gs-chart .line { fill: none; stroke-width: 2; stroke-linejoin: round; }
.explorer .gs-chart .line.compound, .explorer .gs-chart .dot.compound { stroke: var(--compound); }
.explorer .gs-chart .line.linear, .explorer .gs-chart .dot.linear { stroke: var(--linear); }
.explorer .gs-chart .line.levelling, .explorer .gs-chart .dot.levelling { stroke: var(--levelling); }
.explorer .gs-chart .line.linear { stroke-dasharray: 5 4; }
.explorer .gs-chart .dot { fill: var(--panel); stroke-width: 2; }
.explorer .gs-chart line.ceiling { stroke: var(--levelling); stroke-dasharray: 2 4; opacity: .8; }
.explorer .gs-chart .end { font-size: 12px; font-weight: 600; font-variant-numeric: tabular-nums; }
.explorer .gs-chart .end.ceiling { fill: var(--muted); }
.explorer .gs-chart .hit { fill: transparent; }
.explorer .gs-chart .cursor { stroke: var(--rule); stroke-width: 1; }
.explorer .gs-tip { position: absolute; top: .4rem; display: grid; gap: .1rem;
  background: var(--bg); border: 1px solid var(--edge); border-radius: 6px; padding: .35rem .55rem;
  font-size: 12.5px; font-variant-numeric: tabular-nums; pointer-events: none;
  box-shadow: 0 2px 8px var(--raise); }
.explorer .gs-formulas { display: grid; gap: .45rem; margin: .5rem 0 .4rem; }
.explorer .gs-row { display: grid; grid-template-columns: 8.5rem 1fr; gap: .1rem .8rem;
  align-items: baseline; }
.explorer .gs-row.off { opacity: .45; }
.explorer .gs-tag { display: inline-flex; align-items: center; gap: .4rem; font-weight: 600;
  grid-row: span 3; }
.explorer .gs-row code { font: .95rem/1.35 var(--mono); overflow-wrap: anywhere; }
.explorer .gs-worked { font: .95rem/1.35 var(--mono); color: var(--muted); overflow-wrap: anywhere; }
.explorer .gs-row small { color: var(--faint); }
@media (max-width: 640px) {
  .explorer .gs-row { grid-template-columns: 1fr; }
  .explorer .gs-tag { grid-row: auto; }
}
@media (max-width: 640px) {
  .explorer .ge-chain { grid-template-columns: 1fr; }
  .explorer .ge-chain div + div::before { content: "↓"; left: 50%; top: -1.2rem;
    transform: none; }
  .explorer .ge-lines div { flex-direction: column; align-items: flex-start; gap: 0;
    margin-bottom: .3rem; }
}
/* A dropdown box: a <details>, closed until the reader opens it. The summary is the box's
   title, with a chevron that turns when it opens, so it reads as something to press. */
details.admonition > summary { cursor: pointer; list-style: none; margin: 0; }
details.admonition > summary::-webkit-details-marker { display: none; }
details.admonition > summary::after { content: "▸"; display: inline-block; margin-left: .4em;
  transition: transform .15s; }
details.admonition[open] > summary::after { transform: rotate(90deg); }
details.admonition[open] > summary { margin-bottom: .4rem; }
.admonition.tip { border-left-color: var(--go); }
.admonition.important { border-left-color: var(--stop); }

/* Definition boxes for key terms, and a chapter's takeaways, which are drawn the same way with an
   icon of their own. Neither carries a title: a definition names its term in bold, and the
   takeaways sit under a heading that names them. */
.definition, .takeaways, .example { background: var(--panel); border: 1px solid var(--edge);
              border-left: 3px solid var(--accent); border-radius: 6px; padding: .8rem 1rem;
              margin: 1.5rem 0; font-size: .98em; position: relative; padding-left: 3.2rem; }
.definition > :first-child, .takeaways > :first-child, .example > :first-child { margin-top: 0; }
.definition > :last-child, .takeaways > :last-child, .example > :last-child { margin-bottom: 0; }

/* A model is the one thing a chapter's column can never hold: its graph is drawn at a fixed
   width -- 1470px for the widest in the book -- so a narrower card shows less of the graph
   rather than a smaller one. It sits at the chapter's width like everything else, and the
   button over its corner gives it the window and gives it back, in the frame it already has:
   the model is not reloaded, so the sliders the reader has moved stay where they were put,
   and closing it returns them to the paragraph they were reading. The script puts the same
   button on a table or a block of code, but only where one is actually cut off. */
figure.container:has(> iframe) { position: relative; }
.expand { position: absolute; top: .5rem; right: .5rem; z-index: 2; display: flex;
          align-items: center; gap: .35rem; font: 12.5px/1 var(--chrome); color: var(--muted);
          background: var(--bg); border: 1px solid var(--edge); border-radius: 5px;
          padding: .35rem .55rem; cursor: pointer; }
.expand:hover { border-color: var(--accent); color: var(--accent); }
/* A block the script wrapped because its content is wider than the column. The wrapper holds
   the button; the block inside it is untouched, so an editable one is still the same node the
   reader has been typing into.

   The button sits above the block rather than over its corner. Over the corner is fine on a
   model, whose own page reserves room for it in its header, but a table has content in that
   corner: on a 390px phone the control sat on the third column's heading, and once open it sat
   on the header row. Above it, right-aligned, it covers nothing at any width. */
.wide-block { margin: 1.4rem 0; }
.wide-block > :is(pre, table) { margin: 0; }
.wide-block > .expand { position: static; width: fit-content; margin: 0 0 .4rem auto; }
.editable-bar .expand { position: static; }
html.model-open { overflow: hidden; }
/* The box scrolls, because the page behind it cannot: `model-open` sets `overflow: hidden` on
   the document, so anything that leaves this box is unreachable rather than merely off-screen.
   A wide table on a phone did exactly that -- 715px of table in a 412px box, the last three
   columns gone, and nothing to scroll. */
html.model-open #main .expanded { position: fixed; inset: 0; z-index: 40; margin: 0;
          max-width: none; border-radius: 0; background: var(--bg); display: flex;
          flex-direction: column; padding: 0; overflow: auto; overscroll-behavior: contain; }
html.model-open #main .expanded > :is(iframe, pre, table) { flex: 1 1 auto; height: auto;
          max-height: none; max-width: none; width: auto; border: 0; border-radius: 0;
          overflow: auto; }
/* Expanded, the table is as wide as its content, so the box is what scrolls. Left a scroll box
   of its own, with nothing to scroll and `overscroll-behavior-x: contain`, the table kept a
   swipe that started on it: on a phone the columns past the edge could not be reached. */
/* A drawing opens at the width it was drawn at, which is what its text was sized for. */
html.model-open #main .expanded > .drawing { flex: none; width: max-content; margin: auto; }
html.model-open #main .expanded > .drawing > svg { max-width: none; }
html.model-open #main .expanded > table { width: max-content; overflow: visible;
          overscroll-behavior: auto; }
/* Pinned to the window rather than to the box, which is now a scrolling one: laid out in the
   flow it sits at the right-hand edge of the *content*, so on a table wider than the screen the
   way out scrolled away with the columns the reader went looking for.

   Pinned, it is out of the flow, so the box keeps a row for it. Without that it sat on top of
   the first line of the thing it had just opened -- which is the fault the control was moved
   out of the corner to fix, arriving again by the other door. A box whose control is in a bar
   of its own keeps that bar and needs no row. */
html.model-open #main .expanded > .expand { position: fixed; top: .5rem; right: .5rem;
          z-index: 41; margin: 0; }
html.model-open #main .expanded:has(> .expand) { padding-top: 2.7rem; }
html.model-open #main .expanded > figcaption { display: none; }
html.model-open #main .expanded.editable-block { border-radius: 0; }
iframe { width: 100%; border: 1px solid var(--rule); border-radius: 6px; height: 680px; }
iframe.viewer { height: 780px; }
/* Progressive viewer stages in ch02: smaller heights to fit single/few nodes */
iframe.viewer[src*="demand_inputs_single"] { height: 380px; }
iframe.viewer[src*="demand_inputs_initial"] { height: 420px; }
iframe.viewer[src*="demand_inputs_all"] { height: 500px; }
iframe.viewer[src*="demand_horizon_exponent"] { height: 480px; }
/* A model lays itself out from its own width: stacked, then the inputs beside the graph at
   860px, then the detail panel too at 1100px. Each of those is a different height, and one
   fixed box fits none of them. The figure is the model's container, so the box follows.
   Measured at 578px and 791px of content; a browser without container queries keeps 780px,
   which is what every browser had before. */
figure:has(> iframe.viewer) { container-type: inline-size; }
@container (min-width: 860px) { iframe.viewer { height: 600px; } }
@container (min-width: 860px) { iframe.viewer[src*="demand_inputs_single"] { height: 380px; } }
@container (min-width: 860px) { iframe.viewer[src*="demand_inputs_initial"] { height: 420px; } }
@container (min-width: 860px) { iframe.viewer[src*="demand_inputs_all"] { height: 480px; } }
@container (min-width: 860px) { iframe.viewer[src*="demand_horizon_exponent"] { height: 450px; } }
@container (min-width: 1101px) { iframe.viewer { height: 812px; } }
@container (min-width: 1101px) { iframe.viewer[src*="demand_inputs_single"] { height: 380px; } }
@container (min-width: 1101px) { iframe.viewer[src*="demand_inputs_initial"] { height: 420px; } }
@container (min-width: 1101px) { iframe.viewer[src*="demand_inputs_all"] { height: 480px; } }
@container (min-width: 1101px) { iframe.viewer[src*="demand_horizon_exponent"] { height: 450px; } }
/* Drawing one future at a time has two shapes and no more: the inputs beside the pile, or the
   pile above the inputs. Measured at 852px of content beside and 1324px stacked, and the stacked
   one is taller than any phone, which is what the rule below is for. */
figure:has(> iframe.futures) { container-type: inline-size; }
iframe.futures { height: 1344px; }
@container (min-width: 721px) { iframe.futures { height: 856px; } }
@media (max-width: 720px) { iframe { height: 80vh; min-height: 540px; } }
/* Expanded, the window decides the frame's height, not the height the model last reported. */
html.model-open #main .expanded > iframe { height: auto !important; }
/* A model reports its own height, so the floor that stops a phone frame collapsing would hold
   it open under a model shorter than the floor. */
@media (max-width: 720px) { iframe.viewer { min-height: 0; } }

/* A quoted piece of the model the reader may edit where the chapter shows it. Nothing but the
   bar above it says so, so the bar has to carry its weight: what file this is, that it is
   theirs, and the button that acts on it. */
.editable-block { margin: 1.4rem 0; border: 1px solid var(--rule); border-radius: 6px;
                  background: var(--bg); overflow: hidden; }
.editable-block:focus-within { border-color: var(--accent);
                               box-shadow: 0 0 0 3px var(--wash); }
.editable-bar { display: flex; flex-wrap: wrap; align-items: center; gap: .1rem .6rem;
                padding: .3rem .4rem .3rem .9rem; background: var(--panel);
                border-bottom: 1px solid var(--edge); font: 12.5px/1.6 var(--chrome); }
.editable-bar .file { font-family: var(--mono); font-size: 11.5px; color: var(--muted); }
.editable-bar .hint { color: var(--faint); white-space: nowrap; }
.editable-block.changed .editable-bar { background: var(--wash); }
.editable-block.changed .editable-bar .hint { color: var(--accent); font-weight: 600; }
pre.editable { margin: 0; border: 0; border-radius: 0; background: var(--bg);
               caret-color: var(--accent); white-space: pre; overflow-x: auto; }
pre.editable:focus { outline: none; }
/* A problem's instructions are its stub's docstring, in lines wider than a phone and wider than
   a tablet's column. Scrolled, they were read a line at a time sideways; wrapped, they are read.
   Wrapping is display only: the text the Check sends keeps its own line breaks. */
.problem pre.editable { white-space: pre-wrap; overflow-wrap: anywhere; overflow-x: visible; }

/* Buttons */
button { font: 14px/1 var(--chrome); cursor: pointer; border-radius: 5px;
         border: 1px solid var(--rule); background: var(--bg); color: var(--ink);
         padding: .45rem .8rem; }
button:hover:not(:disabled) { border-color: var(--accent); color: var(--accent); }
button:disabled { opacity: .45; cursor: progress; }
button.primary { background: var(--accent); border-color: transparent; color: var(--on-accent);
                 font-weight: 600; padding: .55rem 1.1rem; }
button.primary:hover:not(:disabled) { color: var(--on-accent); filter: brightness(1.1); }

.verdict { font: 600 15px/1.4 var(--chrome); margin: 1rem 0 .3rem; }
.verdict.good { color: var(--go); }
.verdict.bad { color: var(--stop); }

/* A problem's stub, editable under the problem it grades, and the verdict under that: one
   line per test, pytest's own message beside the ones that fail, and everything it said for a
   reader who wants all of it. The command the chapter wrote is a one-line note at the end, in
   the bar's small type, for a desk. */
.problem { margin: 1.4rem 0 1.4rem; }
.problem .editable-block { margin: 0 0 .6rem; }
.problem .desk { margin: 0; font: 12.5px/1.5 var(--chrome); color: var(--faint); }
.problem .desk code { font-size: 11.5px; color: var(--muted); background: none; padding: 0;
                      overflow-wrap: anywhere; }
.check-here { margin-left: auto; padding: .25rem .7rem; font-size: 12.5px; }
.verdicts { font: 13.5px/1.4 var(--chrome); color: var(--muted); margin-bottom: .8rem; }
.verdicts:empty { display: none; }
.verdicts .verdict { margin: .2rem 0 .5rem; }
.tests { list-style: none; margin: 0; padding: 0; border: 1px solid var(--edge);
         border-radius: 6px; background: var(--bg); }
.tests li { position: relative; padding: .45rem .8rem .45rem 1.9rem;
            border-top: 1px solid var(--edge); }
.tests li:first-child { border-top: 0; }
.tests li::before { content: ""; position: absolute; left: .75rem; top: .85rem; width: .55rem;
                    height: .55rem; border-radius: 50%; background: var(--faint); }
.tests li.passed::before { background: var(--go); }
.tests li.failed::before, .tests li.error::before { background: var(--stop); }
.tests .name { font-family: var(--mono); font-size: 12.5px; color: var(--ink); }
.verdicts pre { margin: .35rem 0 0; padding: .45rem .7rem; border: 0; border-radius: 4px;
                background: var(--panel); font-size: 12px; line-height: 1.5;
                white-space: pre-wrap; overflow-wrap: anywhere; }
.verdicts pre.trace { color: var(--stop); }
.verdicts details { margin-top: .6rem; }
.verdicts summary { cursor: pointer; color: var(--faint); font-size: 12.5px; }

/* Carrying on reading. Two targets at the foot of every page, because the contents list is a
   place to look something up and this is the one a reader going front to back actually uses. */
/* Who wrote it and the terms it is under, on every page: small, and below the reading. */
/* A chapter's video summary, at the prose's width, under its title. */
.video { margin: 0 0 1.6rem; }
.video video { width: 100%; border-radius: 6px; background: #000; }
.video figcaption { font: 13px/1.5 var(--chrome); color: var(--muted); margin-top: .4rem; }
.colophon { margin: 2.5rem 0 0; padding-top: 1rem; border-top: 1px solid var(--edge);
            font: 13px/1.5 var(--chrome); color: var(--muted); }
.colophon a { color: inherit; }
.turn { display: flex; gap: .9rem; margin: 3.5rem 0 0; padding-top: 1.4rem;
        border-top: 1px solid var(--edge); }
.turn a { flex: 1 1 0; min-width: 0; display: block; text-decoration: none; color: var(--ink);
          font-family: var(--chrome); border: 1px solid var(--edge); border-radius: 8px;
          padding: .7rem .9rem; }
.turn a:hover { border-color: var(--accent); background: var(--panel); }
.turn .next { margin-left: auto; text-align: right; }
.turn .way { display: block; font-size: 11.5px; font-weight: 600; letter-spacing: .08em;
             text-transform: uppercase; color: var(--faint); margin-bottom: .15rem; }
.turn .what { font-size: 15px; font-weight: 600; line-height: 1.3; }
@media (max-width: 560px) {
  .turn { flex-direction: column; }
  .turn .next { text-align: left; margin-left: 0; }
}

/* On paper the furniture is noise and the controls do nothing. */
@media print {
  .top, .nav, .toc, .editable-bar, .verdicts, .turn, .find, .offline { display: none; }
  .shell { display: block; }
  main { max-width: none; padding: 0; }
  .editable-block { border: 1px solid #ccc; }
  a { color: inherit; }
}
"""


def dark_figures() -> str:
    """One rule per colour a figure is drawn in, so an inline SVG follows the page into the dark.

    The figures are drawn once, in daylight, by ``bench/diagrams.py``, and every one of them is
    written into the page rather than linked, so the stylesheet can reach each fill and stroke.
    Colour by colour rather than a filter: a ceiling is red because red means a ceiling, and
    inverting the page would make it cyan and say nothing.
    """
    from bench.diagrams import DARK_FIGURE

    rules = "\n".join(
        f'  #main svg [fill="{light}"] {{ fill: {dark}; }}\n'
        f'  #main svg [stroke="{light}"] {{ stroke: {dark}; }}'
        for light, dark in DARK_FIGURE.items()
    )
    return f"@media (prefers-color-scheme: dark) {{\n  figure img {{ background: var(--panel); }}\n{rules}\n}}\n"


# Every dark block in the stylesheet -- the palette above and the figure swaps just added --
# rewritten so a reader can overrule their machine. One pass at the end rather than a rule per
# block, so a dark block added later is covered without anybody remembering to cover it.
CSS = both_ways(CSS + dark_figures())


def nav_html(here: str) -> str:
    out = []
    for group in nav():
        title = html.escape(group["title"])
        head = (
            f'<div class="part"><a href="{group["href"]}">{title}</a></div>'
            if group["href"]
            else f'<div class="part">{title}</div>'
        )
        items = "".join(
            f'<li><a class="{"here" if child["href"] == here else ""}" '
            f'href="{child["href"]}">{html.escape(child["title"])}</a></li>'
            for child in group["children"]
        )
        out.append(f"{head}<ul>{items}</ul>")
    return "".join(out)


def toc_html(page: dict) -> str:
    items = contents_of(page)
    # One entry is not a way round a page. The landing page has a single heading, its tagline.
    if len(items) < 2:
        return ""
    body = "".join(
        f'<li class="d{item["depth"]}"><a href="#{item["id"]}">{html.escape(item["text"])}</a></li>'
        for item in items
    )
    return f'<div class="part">On this page</div><ul>{body}</ul>'


#: What a chapter before sampling adds to a viewer's address, naming the chapter it comes before.
#: sizing/viewer/app.js reads it.
UNTAUGHT = f"before={GLOSSARY['sample'][0]}"


def before_sampling(source: str) -> bool:
    """Whether this chapter comes before the one the glossary says teaches what a sample is.

    A model's page opens with the run behind it: the scenario, the samples, the seed. Before that
    chapter none of those mean anything to a reader, and "sample" is a word the book rations.
    """
    order = [c.path for c in CHAPTERS]
    home = next(c.path for c in CHAPTERS if c.slug == GLOSSARY["sample"][0])
    return source in order and order.index(source) < order.index(home)


def render_page(source: str, page: dict, before: Neighbour, after: Neighbour) -> str:
    if before_sampling(source):
        # The viewer reads the flag and uses plain words (sizing/viewer/words.json). It rides in
        # the address, so a reader who opens the model on its own page from here still does not
        # meet the words early.
        for node in walk(page.get("mdast", page)):
            src = str(node.get("src", ""))
            if node.get("type") == "iframe" and src.startswith("/models/"):
                node["src"] = src + ("&" if "?" in src else "?") + UNTAUGHT
    problems = problem_excerpts(source, page)
    toc = toc_html(page)  # taken before the promotion below, which renumbers what it reads
    if source in TITLED_PAGES:
        promote_headings(page)
    link_terms(source, page)
    body = renderer.render(page.get("mdast", page))
    if source == GLOSSARY_PAGE:
        body = anchor_glossary_rows(body)
    if builds_on(source):
        body = body.replace("</h1>", "</h1>" + builds_on(source), 1)
    if video := video_for(source):
        body = with_video(body, video_html(video, source))
    if source not in TITLED_PAGES:
        # The introduction and the part pages carry their name in the front matter and nowhere
        # in the text, so the page opens on a blockquote with nothing above it saying where
        # the reader is.
        body = f"<h1>{html.escape(title_for(source, page))}</h1>" + body
    if problems:
        spec = {
            "pyodide": PYODIDE,
            "wheels": wheels(),
            "runner": problem_wheels(),
            "set": f"problems/{Path(href_for(source)).stem}.json",
            "whole": (ROOT / "tests" / Path(source).stem / "stubs.py").read_text(),
        }
        body += PROBLEMS.replace("__SPEC__", json.dumps(spec))
    headlinks, turn = turning(before, after)
    return PAGE.format(
        title=html.escape(title_for(source, page)),
        css=CSS,
        nav=nav_html(href_for(source)),
        toc=toc,
        body=body,
        search=SEARCH,
        menu=MENU + EXPAND,
        theme=PARENT,
        theme_button=BUTTON,
        text=TEXT_PARENT,
        text_button=TEXT_BUTTON,
        offline=OFFLINE_SCRIPT,
        boot=BOOT_SCRIPT if problems else "",
        headlinks=headlinks,
        turn=turn,
        # The cover says it in its own words, under its byline, so its foot would repeat them.
        colophon="" if source == "cover.md" else COLOPHON,
    )


#: Where a page sits in the reading order, as (href, title). None at either end of the book.
Neighbour = tuple[str, str] | None


def turning(before: Neighbour, after: Neighbour) -> tuple[str, str]:
    """The foot of a page: the two links that carry on reading.

    The order is `page_order()`, which is `myst.yml`'s table of contents and the order this build
    writes the pages in, so the book cannot disagree with itself about what comes next. `rel`
    in the head as well as links in the page: a browser and a crawler both read the first, and
    only a person reads the second.
    """
    head, foot = [], []
    for way, where, label in (("prev", before, "Previous"), ("next", after, "Next")):
        if not where:
            continue
        href, title = where
        head.append(f'<link rel="{way}" href="{html.escape(href)}">')
        foot.append(
            f'<a class="{way}" href="{html.escape(href)}">'
            f'<span class="way">{label}</span>'
            f'<span class="what">{html.escape(title)}</span></a>'
        )
    return "\n".join(head), (f'<nav class="turn">{"".join(foot)}</nav>' if foot else "")


#: What each licence ``myst.yml`` may declare is called, and the file in the repository that
#: holds its text. A licence the book declares and this table does not know stops the build,
#: rather than publishing a page that names no terms.
LICENCES = {
    "CC-BY-NC-4.0": ("CC BY-NC 4.0", "LICENSE"),
    "Apache-2.0": ("Apache 2.0", "LICENSE-CODE"),
}


#: How the book was written, said the same way on the cover and at the foot of every page. The
#: preface's "How this book was made" says what it means.
WRITTEN_WITH = "in collaboration with Claude (Anthropic)"


def colophon() -> str:
    """The foot of every page: who wrote the book, and the terms each part of it is under.

    Read from ``myst.yml``, the one place the licences are declared, so the pages cannot name
    different terms from the repository. Most readers arrive on a chapter rather than the cover,
    and a figure or a model file copied from any page carries these terms with it.
    """
    config = yaml.safe_load((ROOT / "myst.yml").read_text())["project"]
    repo = config["github"].rstrip("/")
    author = config["authors"][0]["name"]

    def terms(spdx: str) -> str:
        name, file = LICENCES[spdx]
        return f'<a href="{repo}/blob/main/{file}">{html.escape(name)}</a>'

    return (
        f'<footer class="colophon">By {html.escape(author)}, {WRITTEN_WITH} · Prose and figures: '
        f"{terms(config['license']['content'])} · Code and models: "
        f"{terms(config['license']['code'])}</footer>"
    )


#: Built once: every page carries the same foot.
COLOPHON = colophon()


def _site() -> str:
    """Where the published book lives, derived rather than typed.

    The host comes from ``myst.yml``'s ``github``, so it cannot disagree with the repository and
    would follow it if the repository moved. Only the sitemap needs it: every link in a page is
    relative, or root-relative and given the base path by ``build-icons.py``.
    """
    config = yaml.safe_load((ROOT / "myst.yml").read_text())
    owner, repo = config["project"]["github"].rstrip("/").split("/")[-2:]
    return f"https://{owner}.github.io/{repo}"


def crawlables(out: Path, pages: list[str]) -> None:
    """A sitemap and a robots.txt, which the theme used to publish and a reader never sees.

    They are the difference between a book a search engine can find and one it cannot, and the
    site URL is derived from the repository rather than typed.
    """
    site = _site()
    urls = "".join(f"  <url><loc>{site}/{href}</loc></url>\n" for href in pages)
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}</urlset>\n"
    )
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {site}/sitemap.xml\n")


#: The files Appendix H's checker lays out beside the toolkit: the verifier the build runs, and
#: what it imports from the harness. The same three harness files a problem that runs the
#: verifier ships, for the same reason (sizing/playground/toolkit.py, ``problem_files``).
CHECKER_FILES = (
    "scripts/verify-models.py",
    "bench/__init__.py",
    "bench/stamp.py",
    "bench/measure.py",
)


def checker_page() -> str:
    """Appendix H's model checker: a pasted file, checked by the toolkit in the reader's tab.

    It carries the toolkit, the verifier, and every stamped measurement a model file can name,
    so a measured constant reads the value the desk reads rather than showing as not yet
    measured. The model results stay behind: a model file cannot name one.
    """
    measurements = {
        path.name: path.read_text()
        for path in sorted((ROOT / "bench" / "results").glob("*.json"))
        if json.loads(path.read_text()).get("target") in ("corpus", "rig", "estate")
    }
    toolkit = {
        "pyodide": PYODIDE,
        "modules": sources(),
        "results": measurements,
        "wheels": wheels(),
        "files": {name: (ROOT / name).read_text() for name in CHECKER_FILES},
    }
    viewer = ROOT / "sizing" / "viewer"
    return (
        (viewer / "checker.html")
        .read_text()
        .replace("__CSS__", both_ways((viewer / "checker.css").read_text()))
        .replace("__FRAME__", FRAME)
        .replace("__BOOT__", BOOT)
        # Inside a <script> element, "</" would end it early; JSON allows the escape.
        .replace("__TOOLKIT__", json.dumps(toolkit).replace("</", "<\\/"))
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--only", help="one page, by chapter label or slug")
    args = parser.parse_args()

    index = renderer.parsed_pages()
    if not index:
        raise SystemExit("no parsed content — run `myst build` first")

    wanted = renderer.page_order()
    if args.only:
        wanted = [
            s
            for s in wanted
            if args.only in s
            or any(args.only in (c.label, c.slug) and c.path == s for c in CHAPTERS)
        ]
        if not wanted:
            raise SystemExit(f"no page matching {args.only!r}")

    # What each page is called here, so a cross-reference resolves to this build rather than to
    # the themed site it was parsed for.
    renderer.PAGES = page_names(index, wanted)

    args.out.mkdir(parents=True, exist_ok=True)
    favicon = ROOT / "public" / "favicon.svg"
    if favicon.exists():
        (args.out / "favicon.svg").write_text(favicon.read_text())
    # Each chapter's video, copied beside the pages. The offline worker does not keep them.
    for source in wanted:
        if video := video_for(source):
            (args.out / "videos").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(video, args.out / "videos" / video.name)
    # Appendix H's model checker, which the appendix embeds from /models/.
    (args.out / "models").mkdir(parents=True, exist_ok=True)
    (args.out / "models" / "custom-model-viewer.html").write_text(checker_page())
    # The index is taken from every page before any page is rendered: rendering promotes the
    # headings, and the index reads the depths MyST wrote.
    records: list[dict] = []
    for source in wanted:
        if source in index:
            page = index[source]
            records += sections_of(source, page, title_for(source, page), href_for(source))
    catalogue = args.out / "search.json"
    catalogue.write_text(json.dumps(records, ensure_ascii=False, separators=(",", ":")))
    print(
        f"  wrote {shown(catalogue)} ({catalogue.stat().st_size:,} bytes, {len(records)} sections)"
    )

    # The reading order, so each page knows what comes before and after it. Built from the
    # pages that are actually being written, so `--only` cannot produce a link to nothing.
    order = [s for s in wanted if s in index]
    reading: list[Neighbour] = [(href_for(s), title_for(s, index[s])) for s in order]

    written = []
    for at, source in enumerate(order):
        target = args.out / href_for(source)
        target.write_text(
            render_page(
                source,
                index[source],
                reading[at - 1] if at else None,
                reading[at + 1] if at + 1 < len(reading) else None,
            )
        )
        written.append(href_for(source))
        print(f"  wrote {shown(target)} ({len(target.read_text()):,} bytes)")
        if Path(source).stem in problem_chapters():
            # The chapter's problem set, beside the pages and named like its page.
            problems = args.out / "problems" / f"{Path(href_for(source)).stem}.json"
            problems.parent.mkdir(exist_ok=True)
            problems.write_text(problem_set(Path(source).stem))
            print(f"  wrote {shown(problems)} ({problems.stat().st_size:,} bytes)")

    crawlables(args.out, written)
    print(f"  wrote {shown(args.out / 'sitemap.xml')} and robots.txt")
    return 0


if __name__ == "__main__":  # pragma: no cover - a thin wrapper around main()
    raise SystemExit(main())
