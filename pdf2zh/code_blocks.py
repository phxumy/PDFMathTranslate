"""Conservative detection of source-code listings before paragraph reflow."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from pdfminer.layout import LTChar

_CODE_FONT_RE = re.compile(
    r"consolas|courier|mono|code|menlo|lucidaconsole|typewriter|cmtt|inconsolata",
    re.IGNORECASE,
)
_MATH_CALLS = frozenset(
    {"sin", "cos", "tan", "log", "exp", "sqrt", "min", "max", "abs", "sum"}
)


def _multiline_call(text: str) -> bool:
    """Certify a complete listing typeset in an ordinary proportional font."""
    if (
        not 4 <= len(text.splitlines()) <= 200
        or len(text) > 12000
        or not re.match(r"^\s*\w+\s*=\s*\w+\.\w+\s*\(", text)
    ):
        return False
    try:
        statements = ast.parse(text.strip()).body
    except (SyntaxError, ValueError, RecursionError):
        return False
    if len(statements) != 1 or not isinstance(statements[0], ast.Assign):
        return False
    call = statements[0].value
    return (
        isinstance(call, ast.Call)
        and len(call.args) >= 3
        and all(
            isinstance(a, ast.Call) and isinstance(a.func, ast.Attribute)
            for a in call.args
        )
    )


def _structured_listing(text: str) -> bool:
    """Certify a complete import, guarded block, call or configuration.

    Use normalized quotes and line breaks for parsing only. All source glyphs
    and indentation stay in the PDF. No code from the document is executed.
    """
    if len(text) > 12000:
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not 2 <= len(lines) <= 200:
        return False
    normalized = "\n".join(lines).translate(str.maketrans("“”‘’", "\"\"''"))
    if re.fullmatch(r"[A-Z][A-Z0-9_]{2,}:", lines[0]):
        config = [
            value
            for value in normalized.splitlines()
            if not value.startswith("#") and not re.fullmatch(r"\.{3,4}", value)
        ]
        return (
            len(config) >= 4
            and sum("_" in line.split(":")[0] for line in config) >= 2
            and all(
                re.fullmatch(
                    r"""[A-Za-z_][A-Za-z_0-9]*:\s*(?:"[^"]*"|'[^']*'|true|false|null|[-+\d.]+)?(?:\s*#.*)?""",
                    item,
                    re.I,
                )
                for item in config
            )
        )
    if not re.match(
        r"^(?:from\s+[\w.]+|import\s+[\w.]+|if\s+__name__\s*==|\w+\s*=\s*\n)",
        normalized,
    ):
        return False
    normalized = re.sub(r"(?m)^(from [\w.]+)\n(import )", r"\1 \2", normalized)
    normalized = re.sub(r"^(\w+\s*=)\n(?=\w+\.\w+\()", r"\1 ", normalized)
    guarded = re.match(r"""^if\s+__name__\s*==\s*["']__main__["']:\n""", normalized)
    if guarded:
        normalized = normalized.replace("\n", "\n    ")
    try:
        body = ast.parse(normalized).body
    except (SyntaxError, ValueError, RecursionError):
        return False
    if len(body) >= 2 and all(
        isinstance(n, (ast.Import, ast.ImportFrom)) for n in body
    ):
        return True
    if len(body) != 1:
        return False
    if guarded and isinstance(body[0], ast.If):
        return len(body[0].body) >= 2 and any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            for n in ast.walk(body[0])
        )
    return (
        isinstance(body[0], ast.Assign)
        and isinstance(body[0].value, ast.Call)
        and isinstance(body[0].value.func, ast.Attribute)
        and len(body[0].value.keywords) >= 2
    )


def _r_assignment_listing(text: str) -> bool:
    """Recognize a complete printed R call without interpreting its contents."""
    if len(text) > 12000 or "<-" not in text:
        return False
    assignment = re.match(
        r"^\s*[A-Za-z.][\w.]*\s*<-\s*(?:[\w.]+::)?[A-Za-z.][\w.]*\s*\(", text
    )
    if not assignment:
        return False
    # Ignore close parentheses and comment markers inside quoted strings.
    # The outer call must be balanced and end at the final token.
    plain = re.sub(
        r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|#[^\r\n]*""",
        lambda m: "" if m[0].startswith("#") else "q",
        text[assignment.end() :],
    ).strip()
    if (
        re.search(r"""['";{}]""", plain)
        or len(re.findall(r"(?:^|,)\s*[A-Za-z.][\w.]*\s*=(?!=)", plain)) < 2
    ):
        return False
    depth = 1
    for i, char in enumerate(plain):
        depth += int(char == "(") - int(char == ")")
        if depth <= 0:
            return depth == 0 and i == len(plain) - 1
    return False


def _r_console_listing(text: str) -> bool:
    """Match R prompts and continuation prompts in a monospaced block."""
    if len(text) > 12000 or not text.lstrip().startswith(">"):
        return False
    # Some PDF producers put a hanging continuation prompt on a baseline
    # of its own. Its continuation must still belong to the current call.
    lines = re.sub(r"(?m)^\s*\+\s*\n[ \t]*", "+ ", text.strip()).splitlines()
    statements = []
    for line in lines:
        line = line.strip()
        if line.startswith("> "):
            statements.append(line[2:].strip())
        elif line.startswith("+ ") and statements:
            statements[-1] += " " + line[2:].strip()
        elif (
            statements
            and (
                statements[-1].endswith("<-")
                or (statements[-1].endswith(",") and re.match(r"[\w.]+\s*=", line))
            )
            and re.search(r"\w\s*\(|[\w.]+\s*=", line)
        ):
            statements[-1] += " " + line
        else:
            return False
    name = r"[A-Za-z.][\w.]*"
    assignment = re.compile(rf"^{name}(?:\[[^\]]+\])?\s*<-\s*\S")
    call = re.compile(rf"^{name}(?:::{name})?\s*\(.*\)\s*$")
    for statement in statements:
        if not (
            assignment.match(statement)
            or call.fullmatch(statement)
            or re.fullmatch(r"for\s*\(.+\bin\b.+\)\s*\{.*<-.*\}", statement)
        ):
            return False
    return any(assignment.match(s) for s in statements) or all(
        re.match(r"^(?:plot|summary|print|data|library|head|str)\s*\(", s)
        for s in statements
    )


def _r_numeric_output(text: str) -> bool:
    """Match numbered numeric output adjacent to a proven console example."""
    if len(text) > 12000:
        return False
    number = r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
    if re.fullmatch(rf"\s*\[1\](?:\s+{number}){{2,80}}\s*", text):
        return True
    header, *rows = re.split(r"\[(\d+),\]", text)
    names = header.split()
    if (
        len(rows) < 4
        or not 2 <= len(names) <= 20
        or not all(re.fullmatch(r"[A-Za-z][\w.]*", n) for n in names)
    ):
        return False
    for i in range(0, len(rows), 2):
        values = rows[i + 1].split()
        if (
            rows[i] != str(1 + i // 2)
            or len(values) != len(names)
            or not all(re.fullmatch(number, s) for s in values)
        ):
            return False
    return True


def _wrapped_schema_fields(header: str, data: str) -> bool:
    """Recognize literal column keys split mid-identifier across two rows."""
    if len(header) > 768 or header.count("-\n") < 3:
        return False
    fields = header.replace("-\n", "").split()
    if not (
        4 <= len(fields) <= 24
        and all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{2,52}", f) for f in fields)
        and any(re.fullmatch(r"[A-Z][A-Z0-9]+_[A-Z0-9_]+", f) for f in fields)
        and sum(bool(re.search(r"[a-z][A-Z]", f)) for f in fields) >= 3
    ):
        return False
    rows = data[:2048].split()[: 2 * len(fields)]
    return (
        len(rows) == 2 * len(fields)
        and all(re.fullmatch(r"[A-Z]{2,8}|[+-]?\d+(?:\.\d+)?", v) for v in rows)
        and sum(bool(re.search(r"\d", v)) for v in rows) >= len(fields)
    )


def _isolated_program(block):
    """Protect short monospace examples surrounded by explanatory prose.

    Match a complete assignment with a call, or several statements in a
    homogeneous code block. Parsing never evaluates the source. Bare
    equations and snippets embedded in a sentence do not qualify.
    """
    lines = block.get("lines", ())
    if not 1 <= len(lines) <= 220 or not all(
        tuple(line.get("dir", (1, 0))) == (1, 0)
        and line.get("spans")
        and all(_CODE_FONT_RE.search(s.get("font", "")) for s in line["spans"])
        for line in lines
    ):
        return False
    rows = ["".join(s.get("text", "") for s in line["spans"]) for line in lines]
    if sum(map(len, rows)) > 16000:
        return False
    text = "\n".join(rows).strip()
    if not re.search(r"(?<![<>!])=(?!=)|^from\s+\w+\s+import\b", text):
        return False
    if (
        len(rows) >= 3
        and re.match(r"^(?:def\s+\w+\s*\(|(?:from\s+\S+\s+)?import\s+)", text)
        and sum(_statement_evidence(row.strip())[0] for row in rows if len(row) < 1000)
        >= 3
        and re.search(r"^\s*\w+\s*=\s*\w", text, re.M)
    ):
        return True
    if re.match(r"^print\s+\w+\s*\n", text) and re.search(
        r"\b(?:dtype|type|shape)\s*=", text
    ):
        return True
    try:
        nodes = ast.parse(text).body
    except (SyntaxError, ValueError, RecursionError):
        nodes = []
    if (
        nodes
        and all(
            isinstance(n, (ast.Assign, ast.AugAssign, ast.ImportFrom, ast.Expr))
            for n in nodes
        )
        and any(
            isinstance(n, ast.Assign)
            and any(
                isinstance(call, ast.Call)
                and (
                    isinstance(call.func, ast.Attribute)
                    or isinstance(call.func, ast.Name)
                    and len(call.func.id) > 2
                    and call.func.id not in _MATH_CALLS
                )
                for call in ast.walk(n)
            )
            for n in nodes
        )
    ):
        return True
    if nodes:
        # A parsed expression without a program-specific call, e.g.
        # max(x, y), must not qualify merely because it has a comma.
        return False
    # A listing's indentation or assignment operator may have been
    # emitted as several independent text lines. Require code syntax
    # in addition to an assignment and a balanced call.
    flat = " ".join(s.strip() for s in rows)
    return bool(
        re.match(r"^(?:\w+\s*,\s*)*\w+\s*=\s*", flat)
        and (re.search(r"\.\w+\s*\(", flat) or re.search(r"\w{3,}\([^()]*,", flat))
        and flat.count("(") == flat.count(")")
        and not re.search(
            r"\b[A-Za-z]{3,}\s+[A-Za-z]{3,}\s+[A-Za-z]{3,}\b", flat.split("#")[0]
        )
    )


def source_listing_rects(page):
    """Protect validated calls including a possible continuation across columns."""
    if page.rotation:
        return ()
    blocks = page.get_text("blocks", flags=0)
    found = []
    height = page.rect.height
    if any("=" in b[4] for b in blocks):
        candidates = page.get_text("dict", flags=0)["blocks"]
        examples = [b for b in candidates if _isolated_program(b)]
        for group in candidates:
            x0, top, x1, bottom = group["bbox"]
            rows = group.get("lines", ())
            if group in examples or (
                len(rows) == 1
                and rows[0].get("spans")
                and tuple(rows[0].get("dir", (1, 0))) == (1, 0)
                and all(
                    _CODE_FONT_RE.search(s.get("font", "")) for s in rows[0]["spans"]
                )
                and re.fullmatch(
                    r"[A-Za-z_]\w{2,}\s*=\s*\d+(?:\.\d+)?",
                    "".join(s["text"] for s in rows[0]["spans"]).strip(),
                )
                and sum(
                    abs(item["bbox"][0] - x0) < 1.5 and abs(item["bbox"][1] - top) < 130
                    for item in examples
                )
                >= 2
            ):
                found.append((x0, height - bottom, x1, height - top))
    if any(block[4].lstrip().startswith("> ") or "<-" in block[4] for block in blocks):
        previous = None
        for block in page.get_text("dict", flags=0)["blocks"]:
            lines = block.get("lines", ())
            if not lines or not all(
                row.get("dir", (1, 0)) == (1, 0)
                and all(_CODE_FONT_RE.search(s.get("font", "")) for s in row["spans"])
                for row in lines
            ):
                previous = None
                continue
            text = "\n".join("".join(s["text"] for s in row["spans"]) for row in lines)
            x0, top, x1, bottom = block["bbox"]
            console = _r_console_listing(text) or _r_assignment_listing(text)
            if console or (
                previous is not None
                and -1 <= top - previous <= 35
                and _r_numeric_output(text)
            ):
                found.append((x0, height - bottom, x1, height - top))
            previous = bottom if console else None
    for i, block in enumerate(blocks):
        text = block[4]
        if _structured_listing(text) or (
            i + 1 < len(blocks)
            and -1 <= blocks[i + 1][1] - block[3] <= 24
            and abs(blocks[i + 1][0] - block[0]) < 2
            and _wrapped_schema_fields(text, blocks[i + 1][4])
        ):
            x0, top, x1, bottom = block[:4]
            found.append((x0, height - bottom, x1, height - top))
            continue
        if "=" not in text or "(" not in text or "." not in text:
            continue
        count = 1
        if not _multiline_call(text):
            if i + 1 == len(blocks) or not _multiline_call(
                text + "\n" + blocks[i + 1][4]
            ):
                continue
            count = 2
        for x0, top, x1, bottom, *_ in blocks[i : i + count]:
            found.append((x0, height - bottom, x1, height - top))
    return tuple(found)


@dataclass
class _CodeLine:
    chars: list[LTChar] = field(default_factory=list)

    @property
    def size(self) -> float:
        return float(self.chars[0].size)

    @property
    def y(self) -> float:
        return float(self.chars[0].y0)

    @property
    def text(self) -> str:
        result = ""
        previous = None
        for char in sorted(self.chars, key=lambda value: value.x0):
            if previous is not None and char.x0 - previous.x1 > 0.3 * self.size:
                result += " "
            result += char.get_text()
            previous = char
        return result.strip()


def _statement_evidence(text: str) -> tuple[bool, bool]:
    """Return (statement, strong evidence); equations alone are never strong."""
    if text.endswith(":") and re.match(r"(?:for|while|if|elif|def|class|with)\b", text):
        # A statement header can only be parsed with a temporary suite.
        source = re.sub(r"^elif\b", "if", text) + "\n    pass"
    else:
        source = text
    try:
        body = ast.parse(source).body
    except (SyntaxError, ValueError):
        return False, False
    if len(body) != 1:
        return False, False
    node = body[0]
    if isinstance(
        node,
        (
            ast.For,
            ast.While,
            ast.If,
            ast.With,
            ast.FunctionDef,
            ast.ClassDef,
            ast.Import,
            ast.ImportFrom,
        ),
    ):
        return True, True
    if not isinstance(
        node,
        (
            ast.Assign,
            ast.AugAssign,
            ast.AnnAssign,
            ast.Expr,
            ast.Return,
            ast.Break,
            ast.Continue,
            ast.Raise,
        ),
    ):
        return False, False
    calls = [value.func for value in ast.walk(node) if isinstance(value, ast.Call)]
    strong = any(
        isinstance(call, ast.Attribute)
        or (
            isinstance(call, ast.Name)
            and len(call.id) > 2
            and call.id not in _MATH_CALLS
        )
        for call in calls
    )
    # DataFrame/array indexing with a member name is distinctly code-like;
    # simple a[i] and x = y remain only weak evidence.
    strong = strong or any(
        isinstance(value, ast.Subscript) and isinstance(value.value, ast.Attribute)
        for value in ast.walk(node)
    )
    if isinstance(node, ast.Expr) and not isinstance(node.value, ast.Call):
        return False, False
    return True, strong


def code_block_chars(children) -> set[LTChar]:
    """Identify multi-line monospaced code, including its comment continuations.

    Font names alone must not protect ordinary prose, reference entries or
    equations. Require at least three valid statements, including two with
    programming-specific syntax, in one spatially continuous font-size group.
    This intentionally leaves ambiguous snippets for the ordinary layout path.
    The original glyphs, not reconstructed text, are returned for preservation.
    """
    chars = []
    for child in children:
        if not isinstance(child, LTChar) or not getattr(child, "upright", True):
            continue
        name = child.fontname
        if isinstance(name, bytes):
            name = name.decode("utf-8", errors="replace")
        if _CODE_FONT_RE.search(name) and child.size > 0:
            chars.append(child)
    lines: list[_CodeLine] = []
    for char in sorted(chars, key=lambda value: (-value.y0, value.x0)):
        if (
            not lines
            or abs(lines[-1].y - char.y0) > 0.25 * char.size
            or not 0.85 <= lines[-1].size / char.size <= 1.15
        ):
            lines.append(_CodeLine())
        lines[-1].chars.append(char)

    groups: list[list[_CodeLine]] = []
    for line in lines:
        if (
            not groups
            or groups[-1][-1].y - line.y > 4 * line.size
            or not 0.85 <= groups[-1][-1].size / line.size <= 1.15
        ):
            groups.append([])
        groups[-1].append(line)

    protected: set[LTChar] = set()
    for group in groups:
        evidence = [_statement_evidence(line.text) for line in group]
        statements = sum(statement for statement, _ in evidence)
        strong = sum(value for _, value in evidence)
        if statements < 3 or strong < 2:
            continue
        # Wrapped comments/calls need not be valid stand-alone Python, but an
        # occasional inline expression must not shelter a prose paragraph.
        non_comments = sum(not line.text.startswith("#") for line in group)
        if statements < 0.45 * non_comments:
            continue
        first = next(
            index for index, (statement, _) in enumerate(evidence) if statement
        )
        last = max(index for index, (statement, _) in enumerate(evidence) if statement)
        # A listing's introductory comments may wrap without repeating '#'.
        # Do not capture ordinary monospaced prose before those comments or
        # after the last statement merely because it uses the same font.
        first = next(
            (index for index in range(first) if group[index].text.startswith("#")),
            first,
        )
        while last + 1 < len(group) and re.match(
            r"(?:#|[)\]}]|(?:else|try|finally)\s*:)", group[last + 1].text
        ):
            last += 1
        protected.update(
            char for line in group[first : last + 1] for char in line.chars
        )
    return protected
