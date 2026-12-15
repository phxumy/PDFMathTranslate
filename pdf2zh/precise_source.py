"""Use local PDF evidence for the plain-text callbacks from Next.

Unlike the Fast layout planner, the Next callback has no page, font, or
paragraph role. Do not send a name list or a run of journal citations to the
ordinary prose validator. Keep the worker protocol free of credentials.
"""

import re
from collections import Counter, defaultdict
from concurrent.futures import Future
from threading import Lock

from pdf2zh.identity_layout import is_marked_byline
from pdf2zh.line_breaking import iter_protected_literals
from pdf2zh.reading_flow import (
    ContinuationEdge,
    SegmentRef,
    build_continuation_groups,
)
from pdf2zh.translation_policy import split_panel_credits

_FORMULA = re.compile(r"\{v\d+\}")
_WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*")
_AFFILIATION_START = re.compile(
    r"(?P<marker>\{v\d+\})\s*(?=Departments?\b|School\b|Faculty\b|"
    r"Institute\b|Laboratory\b|University\b|Center\b|Centre\b)"
)
_CITATION_START = re.compile(r"(?<!\S)(?=\{v\d+\}\s*(?:[A-Z]\.\s*){1,4}[A-Z])")
_JOURNAL_END = re.compile(
    r"(?<=\.)\s+(?:[A-Z][a-z]{2,12}\s+)?(?:[A-Z][a-z]{0,9}\.\s+){2,6}"
    r"(?:19|20)\d{2},\s*\d+,\s*\d+(?:[-–]\d+)?"
    r"(?:;\s*(?:19|20)\d{2},\s*\d+,\s*\d+(?:[-–]\d+)?)*\.?\s*$"
)


def _formula_only(text):
    """Next leaves isolated variables between, or attached to, math runs."""
    if not _FORMULA.search(text) or len(text) > 120 or "@" in text:
        return False
    value = _FORMULA.sub("@", text.strip())
    return bool(
        re.fullmatch(r"(?:@[A-Za-z]|[A-Za-z]@|@\([A-Za-z]\))", value)
        or (
            value.count("@") >= 2
            and re.fullmatch(r"[\s@()=+*/−\d.,\-A-Za-z]+", value)
            and not re.search(r"[A-Za-z]{2}|(?<!@)[A-Za-z](?!@)", value)
        )
    )


def _margin_key(text):
    return re.sub(r"\s+", "", text)


def _columns(blocks, width, height):
    """Keep body blocks on each side of the gutter in physical order."""
    columns = [[], []]
    for block in blocks:
        side = None
        for line in block["lines"]:
            x0, top, x1, bottom = line["bbox"]
            column = 0 if x1 < width * 0.51 else 1 if x0 > width * 0.49 else None
            if column is None or top < height * 0.03 or bottom > height * 0.97:
                side = None
                continue
            text = "".join(span["text"] for span in line["spans"])
            if side != column:
                columns[column].append((top, []))
            columns[column][-1][1].append(text)
            side = column
    result = []
    for column in columns:
        paragraphs = []
        for _, lines in sorted(column, key=lambda item: item[0]):
            text = " ".join(lines).strip()
            if (
                len(re.findall(r"\b[A-Za-z]{2,}\b", text)) >= 6
                and not re.match(
                    r"(?:[\[(]\d+[\])]|(?:Table|Fig(?:ure)?\.?)\s*\d)", text
                )
                and not re.match(r"^[a-z]\s+[A-Z]", text)
                and len(re.findall(r"\d+\.\d+", text)) <= len(text) / 30
            ):
                paragraphs.append(text)
        result.append(paragraphs)
    return result


def _boundary(left, right, kind):
    if not left or not right:
        return None
    a, b = left[-1], right[0]
    if (
        not re.search(r"(?:[a-z]|[a-z]-)$", a)
        or not re.match(r"[a-z]{2,}", b)
        or re.match(r"(?:where|with|which)\b", b)
        or re.search(r"\b(?:given by|reads|obtain|have|becomes)$", a)
        or not re.search(r"\s", b)
    ):
        return None
    return _margin_key(a)[-16:], _margin_key(b)[:16], kind


class PreciseSource:
    """Read the source once before starting the concurrent callback pool."""

    def __init__(self, document, selected):
        margins = Counter()
        joined = {}
        originals = set()
        self.boundaries = []
        self.fragments = defaultdict(list)
        self.pending = {}
        self.lock = Lock()
        self.translations = {}
        previous_page, previous_column = -2, []
        for number in selected:
            page = document[number]
            height = page.rect.height
            blocks = page.get_text("dict", flags=0)["blocks"]
            left, right = _columns(blocks, page.rect.width, height)
            if previous_page + 1 == number:
                pair = _boundary(previous_column, left, "page")
                if pair:
                    self.boundaries.append(pair)
            pair = _boundary(left, right, "column")
            if pair:
                self.boundaries.append(pair)
            previous_page, previous_column = number, right
            on_page = set()
            for block in blocks:
                _, top, _, bottom = block["bbox"]
                lines = [
                    "".join(span["text"] for span in line["spans"])
                    for line in block["lines"]
                ]
                if bottom < height * 0.1 or top > height * 0.9:
                    on_page.update(map(_margin_key, lines))
                for line in lines:
                    # Recover spaces only where a contiguous word in the
                    # callback has a unique separated spelling on a PDF line.
                    words = list(_WORD.finditer(line))
                    for i, word in enumerate(words):
                        originals.add(word[0])
                        key = word[0]
                        for j in range(i + 1, min(i + 6, len(words))):
                            if not line[
                                words[j - 1].end() : words[j].start()
                            ].isspace():
                                break
                            key += words[j][0]
                            if len(key) >= 5:
                                value = line[word.start() : words[j].end()]
                                if joined.setdefault(key, value) != value:
                                    joined[key] = None
            margins.update(on_page)
        self.headers = {value for value, count in margins.items() if count > 1}
        self.spaces = {
            k: v for k, v in joined.items() if v is not None and k not in originals
        }

    def record(self, source, target):
        if len(source) <= 250 and source != target and not _FORMULA.search(source):
            with self.lock:
                self.translations[_margin_key(self._restore(source))] = target

    def plan(self, texts):
        """Match both ends uniquely; never infer or invent a formula token."""
        sources = {SegmentRef(0, i): self._restore(t) for i, t in enumerate(texts)}
        prefixes, suffixes = defaultdict(list), defaultdict(list)
        for ref, value in sources.items():
            key = _margin_key(value)
            prefixes[key[:16]].append(ref)
            suffixes[key[-16:]].append(ref)
        edges = []
        for tail, head, kind in self.boundaries:
            if len(suffixes[tail]) != 1 or len(prefixes[head]) != 1:
                continue
            left, right = suffixes[tail][0], prefixes[head][0]
            if left == right:
                continue
            mode = "line_hyphen_candidate" if tail.endswith("-") else "normal"
            edges.append(ContinuationEdge(left, right, kind, mode, 1.0, ()))
        for group in build_continuation_groups(edges, sources):
            parts = tuple(sources[s.ref][s.start : s.end] for s in group.fragments)
            for index, span in enumerate(group.fragments):
                self.fragments[sources[span.ref]].append(
                    (span.start, span.end, parts, group.edge, index)
                )

    def _joint(self, translator, parts, edge):
        # The two columns can request their fragments concurrently. Do the
        # translation once, outside the lock, and share its validated result.
        with self.lock:
            owner = edge not in self.pending
            future = self.pending.setdefault(edge, Future())
        if owner:
            try:
                future.set_result(
                    translator.translate_continuation_fragments(
                        list(parts), join_kind=f"{edge.kind}:{edge.join_mode}"
                    )
                )
            except BaseException as exc:
                future.set_exception(exc)
        return future.result()

    def _metadata(self, text):
        if _margin_key(text) in self.headers:
            return True
        # Short running heads and catalogue IDs in an older journal PDF can
        # include a page number or a protected page range.
        if re.fullmatch(
            r"(?:\d+\s+)?(?:[A-Z][a-z]{0,9}\.\s*){2,6},?\s*"
            r"(?:Vol\.\s*\d+,\s*No\.\s*\d+,\s*)?(?:19|20)\d{2}"
            r"(?:[ ,]+(?:\d+(?:[-–]\d+)?|\{v\d+\}))*",
            text,
        ):
            return True
        return bool(
            re.fullmatch(r"[A-Z]{2,5}\d{5,9}[A-Z]", text)
            or re.fullmatch(r"DOI:\s*10\.\d{4,9}/\S+", text, re.IGNORECASE)
            or re.fullmatch(r"PACS numbers?\(s\):\s*[\d., A-Za-z+:{}/\-]+", text)
        )

    def translate(self, translator, text):
        if self._metadata(text) or is_marked_byline(text) or _formula_only(text):
            return text
        credits = split_panel_credits(text)
        if credits:
            prefix, names = credits
            return (self._prose(translator, prefix) if prefix else "") + names
        journal = _JOURNAL_END.search(text)
        if journal and re.match(r"\(\d+\)", text):
            return self._prose(translator, text[: journal.start()]) + journal[0]
        parts = _AFFILIATION_START.split(text, maxsplit=1)
        if len(parts) == 3 and is_marked_byline(parts[0]):
            # The final author and first affiliation may have consecutive
            # superscripts. Keep both and separate the two runs of text.
            names, marker, rest = parts
            return names.rstrip() + "\n" + marker + " " + self._prose(translator, rest)
        if text.startswith("{v") and text.count(").") >= 2:
            entries = _CITATION_START.split(re.sub(r"(?<=\.)(?=\{v\d+\})", " ", text))
            entries = [e.strip() for e in entries if e.strip()]
            if len(entries) >= 2 and all(
                re.search(r"\b(?:19|20)\d{2}\b|\barXiv:", entry) for entry in entries
            ):
                return "\n".join(translator.translate_reference_entries(entries))
        return self._prose(translator, text)

    def _restore(self, text):
        def restore_words(value):
            value = _WORD.sub(lambda m: self.spaces.get(m[0], m[0]), value)
            return re.sub(r"(?<=[a-z])\.(?=[A-Z][a-z])", ". ", value)

        chunks = []
        cursor = 0
        for literal in iter_protected_literals(text):
            chunks.extend((restore_words(text[cursor : literal.start]), literal.text))
            cursor = literal.end
        chunks.append(restore_words(text[cursor:]))
        return "".join(chunks)

    def _prose(self, translator, text):
        source = self._restore(text)
        spans = self.fragments.get(source, ())
        if not spans:
            return translator.translate(source)
        out = []
        pos = 0
        for start, end, parts, edge, index in sorted(spans):
            pair = self._joint(translator, parts, edge)
            if pair is None:
                continue
            if source[pos:start].strip():
                out.append(translator.translate(source[pos:start].strip()))
            out.append(pair[index])
            pos = end
        if source[pos:].strip():
            out.append(translator.translate(source[pos:].strip()))
        return "".join(out)
