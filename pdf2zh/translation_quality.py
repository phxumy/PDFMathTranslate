"""Conservative quality checks for translated prose."""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections import Counter
from decimal import Decimal

from pdf2zh.line_breaking import iter_protected_literals
from pdf2zh.source_segmentation import statistical_abbreviation_spans

_NON_CHINESE_WORD = re.compile(
    r"[Ѐ-ӿ]{2,}|[ぁ-ゖァ-ヺ]{2,}|[가-힣]{2,}|[א-ת]{2,}|"
    r"[ء-ي]{2,}|[ก-๎]{2,}|[ऀ-ॿ]{2,}"
)


def has_unexpected_script_in_chinese(source: str, target: str) -> bool:
    """Reject new foreign prose, including one bad item in a mixed batch.

    Retain proper names and quotations already present in the source. Greek
    variables, isolated symbols and Latin scientific names are not evidence
    that a response switched language.
    """
    words = _NON_CHINESE_WORD.findall(target)
    if not words:
        return False
    source_words = {word.casefold() for word in _NON_CHINESE_WORD.findall(source)}
    added = [word for word in words if word.casefold() not in source_words]
    if not added:
        return False
    # Japanese prose shares most of its characters with Chinese. A newly
    # generated run of grammatical hiragana is stronger evidence than Han
    # character counts. A cited Japanese spelling already in the source is safe.
    if any(re.search(r"[ぁ-ゖ]{3,}", word) for word in added):
        return True
    count = sum(map(len, added))
    if not re.search(r"[\u3400-\u9fff\uf900-\ufaff]", target):
        return count >= 3
    return count >= 10 or (len(added) >= 2 and count >= 6)


_FORMULA_PLACEHOLDER_RE = re.compile(r"\{\{v\d+\}\}|\{v\d+\}", re.IGNORECASE)
_INTERNAL_MARKER_RE = re.compile(
    r"\[\[PDF2ZH_(?:FLOW|ITALIC|REF_BOUNDARY)[^\]]*\]\]",
    re.IGNORECASE,
)
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\r\n]*`")
_DISPLAY_DOLLAR_MATH_RE = re.compile(r"\$\$.*?\$\$", re.DOTALL)
_INLINE_DOLLAR_MATH_RE = re.compile(r"(?<!\\)\$(?:\\.|[^$\r\n])*?\$")
_PAREN_MATH_RE = re.compile(r"\\\(.*?\\\)", re.DOTALL)
_BRACKET_MATH_RE = re.compile(r"\\\[.*?\\\]", re.DOTALL)
_EMAIL_RE = re.compile(
    r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
    re.IGNORECASE,
)
_URL_RE = re.compile(
    r"\b(?:https?://|ftp://|www\.)[^\s<>\[\]{}]+",
    re.IGNORECASE,
)
_DOI_RE = re.compile(
    r"\b(?:doi\s*:\s*)?10\.\d{4,9}/[-._;()/:A-Z0-9]+",
    re.IGNORECASE,
)
_ENGLISH_WORD_RE = re.compile(r"[A-Za-z]+(?:['’-][A-Za-z]+)*")
_VISIBLE_SEPARATOR_RE = re.compile(r"[^\w]+", re.UNICODE)
_CLAUSE_BOUNDARY_RE = re.compile(r"[.!?;。！？；\r\n]")
_CHEMICAL_ELEMENTS = frozenset(
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe "
    "Co Ni Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In "
    "Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu "
    "Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np "
    "Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn Nh Fl "
    "Mc Lv Ts Og".split()
)
_NMR_MULTIPLICITIES = frozenset(
    {
        "s",
        "d",
        "t",
        "q",
        "m",
        "br",
        "bs",
        "bd",
        "bt",
        "bq",
        "bm",
        "dd",
        "dt",
        "td",
        "tt",
        "qd",
        "dq",
        "ddd",
        "ddt",
        "dtd",
        "dtt",
        "tdt",
        "sept",
        "quint",
        "hept",
        "tq",
    }
)


def chemical_formula_elements(text: str) -> tuple[str, ...]:
    """Parse only a plain element/stoichiometry chain, never chemical prose."""
    text = unicodedata.normalize("NFKC", text)
    if re.fullmatch(r"(?:[A-Z][a-z]?\d*)+", text) is None:
        return ()
    elements = tuple(re.findall(r"[A-Z][a-z]?", text))
    return (
        elements if all(element in _CHEMICAL_ELEMENTS for element in elements) else ()
    )


def is_scientific_data_cell(text: str) -> bool:
    """Recognize a complete data cell even when its scripts are opaque.

    Both layout engines can turn parts of a decimal, a deuterated formula or
    an NMR multiplicity into formula tokens.  Match the *whole* cell. Neither a
    single capitalized word nor a chemical name is sufficient evidence.
    """
    value = text.strip()
    if not value or len(value) > 512:
        return False
    # Whole rows of labelled serial strings contain no natural language.
    # Require an identifier, both end delimiters and uppercase codes in
    # every field. Captions and explanatory clauses must remain translatable.
    serial = r"\d[’'′]-[A-Z]{10,80}-\d[’'′]"
    series = rf"[A-Za-z][\w.-]{{1,20}}:\s*{serial}"
    if re.fullmatch(rf"{series}(?:;\s*{series})*[.;]?", value) or re.fullmatch(
        rf"{serial}(?:\s*\{{v\d+\}}:\s*{serial})*(?:\s*\{{v\d+\}}:)?[.;]?", value
    ):
        return True
    if len(value) > 100:
        return False
    if re.fullmatch(
        r"(?:MeOH|EtOH|MeCN|DMSO|THF|DCM|DMF)\s*\(\d+(?:\.\d+)?%\s+[A-Z]{2,5}\)[.;]?",
        value,
    ):
        return True
    masked = _FORMULA_PLACEHOLDER_RE.sub("@", value)
    if "@" in value:
        return False
    if re.fullmatch(r"[\d@.,+\-−–±:/()% \t]+", masked):
        return bool(re.search(r"\d", masked) and re.search(r"[\d@][.,±\-−–:/]", masked))
    if re.fullmatch(r"[a-z]+@?(?:,\s*(?:@|\d+(?:\.\d+)?))?", masked):
        multiplicity = re.match(r"[a-z]+", masked)[0]
        return (multiplicity in _NMR_MULTIPLICITIES or multiplicity == "sep") and (
            "@" in masked or "," in masked
        )
    if re.fullmatch(r"(?:BHT|HMPA)@", masked):
        return True
    if re.fullmatch(
        r"(?:[Tt]ransmon|[Ff]luxonium)(?:\s+\d+(?:\.\d+)?\s*[-–−]\s*\d+(?:\.\d+)?){1,5}",
        value,
    ):
        return True
    if re.fullmatch(r"(?:Ar)?CH@?\((?:[omp]|o/p|\d+)\)", masked):
        return True
    if "@" not in masked or not re.fullmatch(r"[A-Za-z@0-9()]+", masked):
        return False
    # D is deuterium in solvent headings. Do not mistake fragments of a
    # sentence (e.g. "In{v1}" or "As{v2}") for element sequences.
    atoms = re.findall(r"[A-Z][a-z]?", masked)
    return (
        len(atoms) >= 2
        and "".join(atoms) == re.sub(r"[@0-9()]", "", masked)
        and all(a in _CHEMICAL_ELEMENTS or a == "D" for a in atoms)
        and any(a in {"C", "H", "D"} for a in atoms)
    )


_SOLUTION_FORMULA = r"[A-Z][a-z]?(?:[A-Z][a-z]?|\d|\{\{?v\d+\}\}?){1,48}"
_SOLUTION_PAIR = re.compile(
    rf"(?<![A-Za-z])(?P<solute>{_SOLUTION_FORMULA})\s*in\s+"
    rf"(?P<solvent>{_SOLUTION_FORMULA})(?![A-Z\d])"
)


def has_reversed_solution_relation(source: str, target: str) -> bool:
    """Reject 'X 中的 Y' when the source identifies X as dissolved in Y.

    Token order alone does not establish which formula is the solvent. Limit
    the check to an explicit pair of chemical formulas and a reversed Chinese
    construction; do not infer roles from an unordered list of reagents.
    """
    if "in " not in source or "中" not in target:
        return False
    for match in _SOLUTION_PAIR.finditer(source):
        solute, solvent = match.groups()
        if solute == solvent or not all(
            re.search(r"\d", formula)
            and chemical_formula_elements(
                _FORMULA_PLACEHOLDER_RE.sub("2", formula).replace("D", "H")
            )
            for formula in (solute, solvent)
        ):
            continue
        if re.search(
            re.escape(solute) + r"\s*中\s*的\s*" + re.escape(solvent),
            target,
        ):
            return True
    return False


def mask_reference_formulas(source: str, target: str) -> tuple[str, str] | None:
    """Validate source formula identities before checking a title for prose.

    A repeated element with a count or a variable stoichiometric suffix is a
    formula, not a sequence of leftover English words. Keep the same complete
    token (including any protected minus sign) in the translated title.
    """
    # An interface between two materials can contain a protected separator
    # in place of the slash. Both sides must parse entirely as elements and
    # survive unchanged, including the identity of the separator.
    interface = re.compile(
        r"(?<![A-Za-z0-9])((?:[A-Z][a-z]?){1,6})(?:/|\{v\d+\})"
        r"((?:[A-Z][a-z]?){1,6})(?![A-Za-z0-9])"
    )
    for match in list(interface.finditer(source)):
        if not all(
            len(s) >= 2 and chemical_formula_elements(s) for s in match.groups()
        ):
            continue
        symbol = re.compile(
            r"(?<![A-Za-z0-9])" + re.escape(match[0]) + r"(?![A-Za-z0-9])"
        )
        if len(symbol.findall(target)) != len(symbol.findall(source)):
            return None
        source, target = symbol.sub(" ", source), symbol.sub(" ", target)
    tokens = re.finditer(r"(?<![A-Za-z0-9])(?:[A-Za-z0-9()+−–-]|\{v\d+\})+", source)
    for token in tokens:
        value = token[0]
        if value.startswith("(") and value.endswith(")"):
            value = value[1:-1]
        if not 3 <= len(value) <= 80:
            continue
        visible = _FORMULA_PLACEHOLDER_RE.sub("", value)
        if not re.search(r"\d", visible) and not re.fullmatch(
            r"[A-Z][a-z]?[-–][A-Z][a-z]?", visible
        ):
            continue
        if visible.count("(") != visible.count(")"):
            continue
        atoms = re.sub(r"[\d()x+−–-]", "", visible)
        if atoms.startswith("A") and re.search(r"\(A\s*:", source):
            atoms = atoms[1:]
        if len(chemical_formula_elements(atoms)) < 2:
            continue
        if not source.count(value):
            continue
        if source.count(value) != target.count(value):
            return None
        source, target = source.replace(value, " "), target.replace(value, " ")
    return source, target


def mask_title_identifiers(source: str, target: str) -> tuple[str, str]:
    """Compare compact technical identifiers as units instead of English words.

    Match only a literal identifier in both texts. Numbers, separators and
    internal hyphens must agree. Never remove adjacent ordinary title words.
    """
    if not re.search(r"[\u3400-\u9fff]", target):
        return source, target
    pattern = re.compile(
        r"(?<![A-Za-z0-9])(?:"
        r"p\d{1,3}(?:[A-Z][a-z]+\d)?"
        r"|[a-z]{1,4}[A-Z]{2,}\d+"
        r"|[a-z]{1,3}[A-Z][A-Za-z]?-\d+-\d[a-z]"
        r"|[A-Z][a-z]{1,4}\d+/[a-z]+-[A-Z]"
        r"|[A-Za-z]+-[A-Z]{2,}-[A-Z][A-Z0-9]*\d[A-Z0-9]*"
        r")(?![A-Za-z0-9])"
    )
    for m in reversed(list(pattern.finditer(source))):
        copy = re.search(
            r"(?<![A-Za-z0-9])" + re.escape(m[0]) + r"(?![A-Za-z0-9])",
            target,
            re.IGNORECASE,
        )
        if copy:
            source = source[: m.start()] + " " + source[m.end() :]
            target = target[: copy.start()] + " " + target[copy.end() :]
    return source, target


def has_truncated_cited_paragraph(source: str, target: str) -> bool:
    """Catch an English translation stopping at a quoted Chinese citation.

    Hidden OCR layers can confuse the closing bracket or a page number. Only
    use a distinctive, unique literal citation at the end of the reply as
    evidence. A short postscript or an ordinary moved footnote is insufficient.
    """
    end = re.search(r'[”"]\s*(\[\d[\dOo]{1,8}\]?)\s*[.。]?\s*$', target)
    if not end or source.count(end[1]) != 1:
        return False
    tail = source.partition(end[1])[2].strip()
    return tail.startswith("。") and len(re.findall(r"[\u3400-\u9fff]", tail)) >= 24


def has_json_output_suffix(source: str, target: str) -> bool:
    """An extraneous JSON terminator can leak even from a valid JSON string."""
    return bool(
        re.search(r'"\s*]\s*}$|"\s*}$', target)
        and "}" not in _FORMULA_PLACEHOLDER_RE.sub("", source)
        and "{" not in _FORMULA_PLACEHOLDER_RE.sub("", target)
    )


def has_changed_author_scope(source: str, target: str) -> bool:
    """Reject narrowing a statement about article authors to correspondence."""
    return bool(
        re.search(
            r"\bauthors?\s+of\s+(?:this|the)\s+(?:Letter|article|paper)\b", source, re.I
        )
        and not re.search(r"\b(?:corresponding|contact)\s+authors?\b", source, re.I)
        and re.search(r"通[讯信訊]作者", target)
    )


def has_suspicious_biomedical_translation(source: str, target: str) -> bool:
    """Reject context-supported terminology errors, not synonym choices."""
    if not re.search(r"\bnumbered\b", source, re.I):
        for count in re.finditer(r"\b0\s*(?:to|[-–])\s*(\d+)\s+cells\b", source, re.I):
            if re.search(
                rf"0\s*(?:至|到|[-–~～])\s*{re.escape(count[1])}\s*[号號]\s*[细細]胞",
                target,
            ):
                return True
    # A compound name beginning with paired IUPAC locants does not introduce
    # an additional compound label. Reject only the explicit duplicated shape
    # "compound 5, 5,5-..."; ordinary independent compound numbers stay valid.
    normalized_target = unicodedata.normalize("NFKC", target)
    for name in re.finditer(
        r"\bcompound\s+(\d{1,2})\s*,\s*(\d{1,2})\s*[-‐‑–—]\s*(?:di|tri|tetra)[A-Za-z]+",
        source,
        re.I,
    ):
        first, second = (re.escape(name[index]) for index in (1, 2))
        if re.search(
            rf"化合物\s*{first}\s*[,:(]\s*{first}\s*,\s*{second}\s*[-‐‑–—]",
            normalized_target,
        ):
            return True
    if (
        re.match(r"\s*Table\s+\d+\.", source, re.I)
        and re.search(r"\brat\b", source, re.I)
        and re.search(r"\bhuman\s+in\s+vitro\s+metabolism\b", source, re.I)
        and not re.search(r"\b(?:microsom\w*|RLM|HLM)\b", source, re.I)
        and re.search(r"肝微粒[体體]", target)
    ):
        return True
    number = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    quantity_pair = re.compile(
        rf"\(\s*(?P<quantity>{number})\s*"
        r"(?:[munµμ]?g|kg|[mµμu]?L)\s*[,;]\s*"
        rf"(?P<amount>{number})\s*(?:[munµμ]?mol)\s*\)",
        re.I,
    )
    clean_source = _INTERNAL_MARKER_RE.sub(
        " ", _FORMULA_PLACEHOLDER_RE.sub(" ", unicodedata.normalize("NFKC", source))
    )
    pairs = list(quantity_pair.finditer(clean_source))
    if pairs:
        clean_target = _INTERNAL_MARKER_RE.sub(
            " ", _FORMULA_PLACEHOLDER_RE.sub(" ", unicodedata.normalize("NFKC", target))
        )
        target_values = {
            Decimal(match[0])
            for match in re.finditer(
                rf"(?<![A-Za-z0-9.]){number}(?![\d.])", clean_target
            )
        }
        if any(
            Decimal(pair[key]) not in target_values
            for pair in pairs
            for key in ("quantity", "amount")
        ):
            # Explicit parenthesized reagent mass/volume plus molar amount must
            # survive. Compare values, allowing 123.0 and Chinese unit names;
            # protected formula/style IDs must not masquerade as retained data.
            return True
    standalone = r"(?<![A-Za-z-]){}(?![A-Za-z0-9-])"
    if re.search(standalone.format("dichloromethane"), source, re.I) and not re.search(
        standalone.format("chloromethane"), source, re.I
    ):
        # Dropping the chlorine count changes the solvent. Preserve opaque
        # formulas/standard abbreviations, and do not confuse a legitimately
        # co-mentioned chloroform reagent with a mistranslated dichloromethane.
        visible_target = _INTERNAL_MARKER_RE.sub("", target)
        for solvent in re.finditer(r"([一二三四单單]?)氯甲烷", visible_target):
            count = solvent[1]
            if count in {"", "一", "单", "單"}:
                return True
            if count == "三" and not re.search(
                standalone.format("(?:trichloromethane|chloroform)"), source, re.I
            ):
                return True
            if count == "四" and not re.search(
                standalone.format(r"(?:tetrachloromethane|carbon\s+tetrachloride)"),
                source,
                re.I,
            ):
                return True
    if (
        re.search(r"\bdesign(?:ing)?\s+(?:new|novel)\s+targets\b", source, re.I)
        and re.search(r"\b(?:physical|physicochemical)\s+properties\b", source, re.I)
        and re.search(r"\b(?:substituents?|heterocycles?|cLogD)\b", source, re.I)
        and re.search(r"靶[标標点點]", target)
    ):
        # Synthetic targets whose substituents/properties are being designed
        # are target compounds, not biological binding targets.
        return True
    solvent_word = r"(?<![A-Za-z])dioxane(?![A-Za-z0-9-])"
    if re.search(solvent_word, target) and re.search(r"[\u3400-\u9fff]", target):
        for solvent in re.finditer(solvent_word, source):
            before = source[max(0, solvent.start() - 80) : solvent.start()]
            after = source[solvent.end() :]
            if (
                re.search(r"\b(?:in|solvent)\s+(?:1,4-)?$", before)
                or re.search(
                    r"\b(?:dissolved|diluted|suspended|stirred|heated)\b[^.;!?]*$",
                    before,
                    re.I,
                )
                or re.match(r"\s*\(\s*\d+(?:\.\d+)?\s*(?:mL|ml|L|[µμ]L)\b", after)
                or re.match(r"\s*,\s*\d+(?:\.\d+)?\s*°\s*C\b", after)
            ):
                # A standalone solvent name in a procedure is ordinary prose.
                # Do not match benzodioxane, dioxane-yl names or capitalized
                # company/product names; protected formula glyphs stay intact.
                return True
    if (
        re.search(r"\b(?:WRN|helicase)\b", source, re.I)
        and re.search(r"\bapo(?:protein|\s+protein)\b", source, re.I)
        and not re.search(r"\b(?:cofactor|prosthetic|heme|haem)\b", source, re.I)
        and re.search(r"(?:脱|脫|去)辅基|(?:脱|脫|去)輔基", target)
    ):
        return True
    if (
        re.search(r"\b(?:WRN|proteins?)\b", source, re.I)
        and re.search(r"\bintact\s+(?:protein\s+)?mass\s+spectrometry\b", source, re.I)
        and re.search(r"完整(?:质量质谱|質量質譜)", target)
    ):
        return True
    if re.search(
        r"\binitiated\s+by\s+the\s+addition\s+of\s+"
        r"(?:\d+\s*(?:\{v\d+\}|[×x])?\s*)?substrate\s+mixture\b",
        source,
        re.I,
    ) and re.search(r"向[^。；;]{0,60}底物混合(?:物|液)(?:中)?加入(?:反应|反應)(?:物|组分|組分)", target):
        return True
    if re.search(
        r"\bn\.\s*d\.\s*[-–—:=]\s*not\s+(?:determined|detected)\b", source, re.I
    ):
        if re.search(r"日期(?:不详|不詳|未知|不明)|无日期|無日期", target):
            return True
    if re.search(r"\bcolumn\b", source, re.I) and re.search(r"\bLux\b", source):
        product = re.search(r"\bCellulose-\d+\b", source)
        if product and (
            re.search(r"\bLux\b", target, re.I) is None
            or re.search(re.escape(product[0]), target, re.I) is None
        ):
            return True
    return bool(
        re.search(r"\bdirect[-‐‑ ]to[-‐‑ ]biology\b", source, re.I)
        and re.search(r"直接(?:进入|進入)?生物[学學]", target)
    )


def _is_mass_spectrometry_readout(text: str) -> bool:
    """Recognize an m/z readout, including protected ion/adduct punctuation."""
    visible = _FORMULA_PLACEHOLDER_RE.sub(" ", text)
    visible = _INTERNAL_MARKER_RE.sub(" ", visible)
    if (
        re.match(r"^\s*(?:(?:HRMS|MS|APCI\s+MS)\s*[:;,]?\s*)?m\s*/\s*z\b", visible)
        is None
    ):
        return False
    if (
        re.search(r"\d", visible) is None
        and _FORMULA_PLACEHOLDER_RE.search(text) is None
    ):
        return False
    words = re.findall(r"[A-Za-z]+", visible)
    allowed = {
        "m",
        "z",
        "MS",
        "HRMS",
        "ES",
        "ESI",
        "EI",
        "CI",
        "APCI",
        "APPI",
        "MALDI",
        "TOF",
        "FAB",
        "M",
        "H",
        "Na",
        "K",
        "Li",
        "NH",
        "Cl",
        "tBu",
        "tBu",
    }
    return (
        all(word in allowed for word in words)
        and re.search(
            r"[^\d\s.,;:()\[\]{}=+−\-–—±/%⁺⁻]",
            re.sub(r"[A-Za-z]+", "", visible),
        )
        is None
    )


def is_spectroscopy_peak_list(text: str) -> bool:
    """Recognize numerical NMR/MS data without admitting chemical prose.

    A page continuation can begin in the middle of an NMR list. Its multiplicity
    letters and Hz units are data, not untranslated English. Require several
    decimal shifts (or an NMR header with protected shifts) plus an NMR
    unit/integration signal and a closed vocabulary;
    even a single natural-language or solvent word keeps the normal prose route.
    """
    if _is_mass_spectrometry_readout(text):
        return True
    combined = re.search(r";\s*(?=(?:[A-Z][A-Z -]*\s+)?m\s*/\s*z\b)", text)
    if combined is not None:
        # A short NMR tail and its following MS readout can share one sentence
        # chunk. Each side must independently satisfy the closed data grammar.
        return is_spectroscopy_peak_list(
            text[: combined.start()]
        ) and _is_mass_spectrometry_readout(text[combined.end() :])
    visible = _FORMULA_PLACEHOLDER_RE.sub(" ", text)
    visible = _INTERNAL_MARKER_RE.sub(" ", visible)
    multiple_shifts = len(re.findall(r"\d+\.\d+", visible)) >= 2
    protected_shifts = (
        len(_FORMULA_PLACEHOLDER_RE.findall(text)) >= 2
        and re.search(r"\bNMR\b", visible)
        and re.search(r"\b(?:MHz|Hz|ppm)\b", visible)
    )
    if not (multiple_shifts or protected_shifts):
        return False
    if not re.search(r"\b(?:MHz|Hz|ppm)\b|\d+H\b", visible):
        return False
    # Conjunctions between numeric shifts and a count before a multiplicity
    # are data notation (e.g. 1.16 and 1.32 (9H, 2 x bs)), not free prose.
    # Validate each occurrence before extending the otherwise closed vocabulary.
    number = r"(?:\d+(?:\.\d+)?|\.\d+)"
    multiplicity = "|".join(
        sorted(_NMR_MULTIPLICITIES, key=lambda word: (-len(word), word))
    )
    if re.search(r"\band\b", visible) and not any(
        re.search(r"\d+\s*H\b", group) and re.search(rf"\b(?:{multiplicity})\b", group)
        for group in re.findall(r"\([^()]*\)", visible)
    ):
        # A pair of values with a unit ("6.43 and 5.07 ppm") is still prose.
        # The special conjunction allowance needs an actual peak integration
        # and multiplicity record, not just NMR-looking units or decimals.
        return False
    for match in re.finditer(r"\band\b", visible):
        if (
            re.search(rf"(?<![\w.]){number}\s*$", visible[: match.start()]) is None
            or re.match(rf"\s*{number}(?![\w.])", visible[match.end() :]) is None
        ):
            return False
    for match in re.finditer(r"\bx\b|×", visible):
        if (
            re.search(r"(?<![\w.])\d+\s*$", visible[: match.start()]) is None
            or re.match(rf"\s*(?:{multiplicity})\b", visible[match.end() :]) is None
        ):
            return False
    words = re.findall(r"[A-Za-z]+", visible)
    allowed = {
        "H",
        "C",
        "F",
        "P",
        "N",
        "B",
        "Si",
        "Hz",
        "MHz",
        "kHz",
        "ppm",
        "J",
        "NMR",
        "MS",
        "HRMS",
        "ESI",
        "M",
        "DMSO",
        "CDCl",
        "CD",
        "D",
        "O",
        "and",
        "x",
    } | _NMR_MULTIPLICITIES
    nonwords = re.sub(r"[A-Za-z]+", "", visible)
    return (
        bool(words)
        and all(word in allowed for word in words)
        and re.search(r"[^\d\s.,;:()\[\]{}°=+−\-–—±/δ×]", nonwords) is None
    )


def is_measurement_unit_fragment(text: str) -> bool:
    """Recognize complete scientific unit fragments with outer punctuation."""
    punctuation = r"[\s()[\]{},.;:!?（）［］，。；：！？]*"
    if re.fullmatch(r"\s*(?:\{v\d+\}|\{\{v\d+\}\})?\s*[kMG]?Hz[.,;)]?\s*", text):
        return True
    # Carbon or oil equivalents normalized by floor area and time are
    # compound units even if the time denominator is printed as a word.
    if re.fullmatch(
        r"\s*(?:(?:CO[2₂]eq|Oileq)\s*(?:\*|·|×)\s*)?"
        r"(?:kg|[kM]?Wh|[kMG]?J)\s*/\s*"
        r"(?:m[2²]\s*/\s*(?:yr|year)|(?:yr|year)\s*/\s*m[2²])\s*",
        text,
    ):
        return True
    # Concentration per mass, e.g. a carbon-cycle conversion factor.
    # The reciprocal exponent can include the closing parenthesis as a run.
    if re.fullmatch(
        rf"{punctuation}pp[mbt]v?\s+[kMGTPE]?[gt](?:C|CO2)?"
        rf"\s*(?:\{{v\d+\}}|\^?[-−]1|⁻¹){punctuation}",
        text,
    ):
        return True
    return (
        re.fullmatch(
            rf"{punctuation}(?:(?:mm|cm|m)\s*/\s*s|pmol\s+CYP\s*/\s*mg\s+HLM){punctuation}",
            text,
        )
        is not None
    )


_QUANTITY_TOKEN = re.compile(
    r"(?<![A-Za-z0-9.])(?P<number>(?:\d+\.)?\d+)\s*"
    r"(?P<unit>(?:[pmnfμµukMG]?(?:g|mol|U|J|W|N)\s+)?"
    r"[pmnfμµukMG]?(?:L|l|g|m|s|mol|K|Hz))?\s*"
    r"(?P<token>\{v\d+\}|\{\{v\d+\}\})"
)


def measured_quantity_matches(text: str, values: dict[str, str]):
    """Bind a number to the protected unit or exponent that follows it.

    A translation can preserve every token in order but swap the quantities
    on either side. Use only recognized units and exponents, never an
    arbitrary equation, footnote number or label.
    """
    for match in _QUANTITY_TOKEN.finditer(text):
        if "\n" in match[0] or "\r" in match[0]:
            continue
        token = match["token"]
        formula = values.get(token, "").strip()
        unit = match["unit"] or ""
        if unit:
            if not re.fullmatch(
                r"(?:\^\{[−-][1-4]\}|[−-][1-4]|⁻[¹²³⁴])[),.;]?", formula
            ):
                continue
        elif not re.fullmatch(
            r"(?:[pmnfμµukMGT]?(?:L|M|g|s|mol|Hz|V|W|J|A|Pa|m)|(?:[°◦]|\^\{[°◦]\})[CF]|±\s*\d+(?:\.\d+)?\s*%|"
            r"[×⋅]\s*10(?:[−+-]?\d{1,3}|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]{1,3}))[),.;]?",
            formula,
        ):
            continue
        yield match


def measurement_bindings(text: str, values: dict[str, str]) -> Counter:
    return Counter(
        (m["token"], m["number"], "".join((m["unit"] or "").split()))
        for m in measured_quantity_matches(text, values)
    )


_EDGE_VALUE = r"[+−–-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?"
_RIGHT_QUANTITY = re.compile(
    rf"{_EDGE_VALUE}(?:[ \t]*(?:[–—~～至到]|-(?!\s))\s*{_EDGE_VALUE})?"
)
_RELATION = r"[=≈∼≃≡<>≤≥≲≳]"
# A legacy Symbol encoding may put the same nonbreaking-space code on
# both sides of a relation. Only accept the paired pattern for binding.
# Keep the actual glyphs and their original positions in the PDF.
_VALUE_IN_TOKEN = re.compile(
    rf"(?:{_RELATION}\s*|\uf0a0{_RELATION}\uf0a0){_EDGE_VALUE}$"
)


def trailing_quantities(text, values, *, allow_connector=False):
    """Return the visible half of a measurement ending outside a math token.

    There are two cases: a relation followed by a number and unit, or a
    relation with its value already inside the glyph run and only the unit
    outside. Do not interpret a variable index or footnote as a measurement.
    """
    for m in re.finditer(r"\{v\d+\}", text):
        formula = values.get(m[0], "").strip()
        relation = re.search(_RELATION + "$", formula)
        if not relation and not _VALUE_IN_TOKEN.search(formula):
            continue
        start = m.end()
        connector = (
            re.compile(r"[ \t]*(?:等于|约为|为|是)[ \t]*").match(text, start)
            if allow_connector
            else None
        )
        if connector:
            start = connector.end()
        while start < len(text) and text[start] in " \t":
            start += 1
        number = _RIGHT_QUANTITY.match(text, start) if relation else None
        if relation and not number:
            continue
        pos = number.end() if number else start
        unit = _UNIT_AFTER_VALUE.match(text, pos)
        if not unit:
            continue
        value = re.sub(r"\s+", "", number[0]) if number else ""
        if value.startswith("–"):
            value = "-" + value[1:]
        value = re.sub(r"(?<=\d)[–—~～至到-](?=\d)", "–", value)
        key = (m[0], value.replace("−", "-"), unit_after_value(text, pos))
        yield key, (m.start(), unit.end()), (m.end(), start) if connector else None


def edge_bindings(text, values):
    return Counter(key for key, _, _ in trailing_quantities(text, values))


def measurement_spans(text, values, *, attached=()):
    """Use the same physical groups for pre-wrapping and content checks."""
    ranges = [m.span() for m in measured_quantity_matches(text, values)]
    ranges.extend(attached)
    for (marker, _, _), (start, end), _ in trailing_quantities(text, values):
        # A variable or numerator can end just before the protected
        # relation. Keep that prefix on the same line as its value.
        prefix = re.search(
            r"(?<![\w./])([A-Za-zΑ-ω](?:/\d+)?)$", text[:start], re.ASCII
        )
        if prefix and re.match(
            rf"^(?:[Α-ω])?\uf0a0?{_RELATION}", values.get(marker, "")
        ):
            start = prefix.start(1)
        ranges.append((start, end))
    ranges.extend(
        m.span()
        for m in re.finditer(r"(?<![\d.])\d+(?:\.\d+)?[ \t\u00a0]*[%％‰]", text)
    )
    # Text emitters can separate a Greek variable from its scripted
    # suffix, and a scalar from a fractional or decimal continuation.
    for part in re.finditer(
        r"(?<![A-Za-z0-9.])(?P<base>[Α-Ωα-ωΩ]|[A-Za-z]|\d+)"
        r"[ \t\u00a0]*(?P<token>\{v\d+\})",
        text,
    ):
        base = part["base"]
        tail = values.get(part["token"], "").strip()
        if (
            re.match(r"^/[A-Za-z0-9Α-Ωα-ω]", tail)
            or base.isdigit()
            and re.match(r"^(?:\.\d|[≤≥≲≳])", tail)
            or not base.isascii()
            and re.match(r"^[A-Za-z](?:$|[=≈≃/<>≤≥(])", tail)
        ):
            ranges.append(part.span())
    # A roman function name between two math faces is sometimes the
    # only prose on a line of mathematics. Keep the argument attached.
    for item in re.finditer(
        r"(?:(\{v\d+\})[ \t]*)?(?<![A-Za-z])((?:exp|sin|cos|log|ln)[ \t]*(\{v\d+\}))",
        text,
    ):
        before = values.get(item[1], "")
        argument = values.get(item[3], "")
        if argument.startswith("("):
            unmatched = before.count("[") > before.count("]") and "]" in argument
            ranges.append((item.start() if unmatched else item.start(2), item.end()))
    for number in re.finditer(
        r"(?<![\dA-Za-z.])\d+(?:\.\d+)?(?:[ \t]*[–—~～至到-][ \t]*\d+(?:\.\d+)?)?(?=[ \t\u00a0])",
        text,
    ):
        unit = _UNIT_AFTER_VALUE.match(text, number.end())
        if unit:
            ranges.append((number.start(), unit.end()))
    # The source may use a protected thin-space glyph to separate a
    # number from the unit. Its printed exponent belongs on this line too.
    for number in re.finditer(r"(?<![\dA-Za-z.])\d+(?:\.\d+)?[ \t]*(\{v\d+\})", text):
        gap = values.get(number[1], "")
        if gap and re.fullmatch(r"[ \t\u00a0\u2009\u202f]+", gap):
            unit = _UNIT_AFTER_VALUE.match(text, number.end())
            if unit:
                ranges.append((number.start(), unit.end()))
    # Unit exponents or inverse powers can live in a separate inline
    # math object. A bare citation after a unit must remain independent.
    extended = []
    for start, end in ranges:
        tail = _FORMULA_UNIT_SUFFIX.match(text, end)
        if tail and re.match(
            r"^(?:[−-]\d+|[⁻⁺][⁰¹²³⁴⁵⁶⁷⁸⁹]+)", values.get(tail[1], "")
        ):
            end = tail.end()
        extended.append((start, end))
    merged = []
    for start, end in sorted(extended):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _restore_quantity_adjacency(source, target, values):
    bindings = edge_bindings(source, values)
    if not bindings:
        return target
    for key, _, gap in reversed(
        list(trailing_quantities(target, values, allow_connector=True))
    ):
        if (
            gap
            and bindings[key] == 1
            and source.count(key[0]) == target.count(key[0]) == 1
        ):
            # The relation is already painted. Remove only an inserted
            # copula, never a changed value, comparison or qualifier.
            if "约" in target[gap[0] : gap[1]] and not re.search(
                "[≈∼≃]", values[key[0]]
            ):
                continue
            target = target[: gap[0]] + " " + target[gap[1] :]
    return target


def normalize_scientific_reflow(
    source: str, target: str, values: dict[str, str]
) -> str:
    """Apply post-translation checks that need both the source and the drawn atoms."""
    target = _restore_quantity_adjacency(source, target, values)
    # A backend can repeat a parenthesized measurement that was already
    # included in a protected glyph run. Require the *entire* quantity,
    # an unambiguous marker and no separate measurement in the source.
    for m in reversed(
        list(
            re.finditer(
                r"(\{v\d+\})[ \t]*[（(][ \t]*(\d+(?:\.\d+)?)[ \t]*([fpnμµumckMGT]?(?:s|Hz|V|K|m|W))[ \t]*[）)]",
                target,
            )
        )
    ):
        if (
            source.count(m[1]) == target.count(m[1]) == 1
            and re.sub(r"\s+", "", values.get(m[1], "")).endswith(
                "(" + m[2] + m[3] + ")"
            )
            and not re.search(
                r"(?<![\d.])"
                + re.escape(m[2])
                + r"\s*"
                + re.escape(m[3])
                + r"(?![A-Za-z])",
                source,
            )
        ):
            target = target[: m.start()] + m[1] + target[m.end() :]
    # An English "ref." is frequently separated from its number by a
    # protected thin space. Its punctuation is not a Chinese full stop.
    for ref in re.finditer(r"\brefs?\.\s*(\{v\d+\})(?P<close>\)?)\.", source, re.I):
        mark = ref[1]
        if not re.fullmatch(r"\s*\d{1,4}\s*", values.get(mark, "")):
            continue
        label = r"((?:文献|参考文献)\s*" + re.escape(mark) + r")"
        if ref["close"]:
            target = re.sub(label + r"。(?=[）)]。)", r"\1", target)
        elif re.search(r"\b(?:in|of|from)\s*$", source[: ref.start()], re.I):
            target = re.sub(label + r"。(?=中(?:的|所|给出|采用))", r"\1", target)
    if "Josephson junction" in source and "sub x//" in source:
        stack = re.compile(
            r"(?<![A-Za-z])([A-Z][a-z]?)/([A-Z][a-z]?O)/\s*sub\s+x//\1(?![A-Za-z])"
        )
        if stack.findall(source) == stack.findall(target):
            target = stack.sub(r"\1/\2ₓ/\1", target)
    # A reference can wrap inside its abbreviated journal name. Rejoin
    # only the confirmed journal and complete volume/page/year sequence.
    if "Laser Pho-" in source:
        for tail in re.finditer(
            r"\bLaser Pho-\s+ton\. Rev\. \d{1,3},\s*\d{2,7}(?:[–-]\d{2,7})? \((?:19|20)\d{2}\)",
            source,
        ):
            if target.count(tail[0]) == source.count(tail[0]):
                target = target.replace(
                    tail[0], re.sub(r"Pho-\s+ton\.", "Photon.", tail[0])
                )
    # In a long paragraph the model may keep the count token in order
    # but leave it alone after the final full stop. Require the exact
    # source noun and a single matching target clause before moving it.
    count = re.search(
        r"(?P<label>\{v\d+\})\s+phys(?:-\s*)?ical errors on consecutive rounds "
        r"are needed to generate a logical error\.\s*$",
        source,
    )
    if count:
        mark = count["label"]
        if source.count(mark) == target.count(mark) == 1 and re.fullmatch(
            r"[a-zA-Z][−+-]\d{2,5}", values.get(mark, "").replace(" ", "")
        ):
            target = re.sub(
                r"需要(?:在)?连续轮次中出现物理错误([，,]才能产生逻辑错误。)\s*"
                + re.escape(mark)
                + r"\s*$",
                "需要在连续轮次中出现" + mark + r"个物理错误\1",
                target,
            )
    if (
        source.startswith("Received:")
        and "Accepted:" in source
        and re.fullmatch(
            r"Received:\s+\d+ [A-Za-z]+ \d{4}\s+(?:Revised:\s+\d+ [A-Za-z]+ \d{4}\s+)?"
            r"Accepted:\s+\d+ [A-Za-z]+ \d{4}",
            source.strip(),
        )
    ):
        target = re.sub(
            r"(?<=日)[ \t]*(?=(?:修订|修回|接收|接受)(?:日期)?[：:])", "；", target
        )
    if re.search(
        r"\sCorrespondence:\s+[^@()\n]{3,65}\s*\([^@\s]+@[^@\s]+\)\s*$", source
    ):
        contact = re.search(
            r"(?<=[\u3400-\u9fff])[ \t]*((?:通讯|通信)作者[：:])", target
        )
        if contact and len(re.findall(r"(?:通讯|通信)作者[：:]", target)) == 1:
            target = target[: contact.start()] + "\n" + target[contact.start(1) :]
    if "。[" in target or "。 [" in target:
        for literal in iter_protected_literals(source):
            cite = source[literal.start : literal.end]
            if (
                literal.kind == "journal"
                and source.count(cite) == target.count(cite) == 1
                and re.search(r"\bet al\.\s*$", source[: literal.start])
                and re.match(r"[.,]", source[literal.end :])
            ):
                target = re.sub(
                    r"(?<=[\u3400-\u9fff])。\s*(?=" + re.escape(cite) + r"[，。])",
                    "",
                    target,
                )
    target = normalize_circuit_family(source, target)
    target = normalize_overlap_definition(source, target, values)
    target = normalize_project_names(source, target, values)
    target = normalize_list_cross_reference(source, target)
    # A single math-font run can contain the end of an aside, a
    # semicolon and the start of the next numbered step: ");(3".
    # Prevent an inserted sentence stop between that label and its text.
    for label in re.finditer(r"(\{v\d+\})\)\s+[A-Z][a-z]{2,}\b", source):
        token = label[1]
        step = re.fullmatch(r"\)\s*;\s*\(([2-9]|[1-9]\d)", values.get(token, ""))
        if (
            step
            and source.count(token) == target.count(token) == 1
            and f"({int(step[1])-1})" in source[: label.start()]
        ):
            target = re.sub(
                re.escape(token) + r"[)）]。?(?=[\u3400-\u9fff])",
                # Normal CJK line breaking can now keep the closers
                # with the preceding word and the list label together.
                f"）；（{step[1]}）",
                target,
            )
    target = normalize_panel_closers(source, target, values)
    # In some publisher files the closing mark of a supplementary
    # locator is absent. Restore it in the translated sentence only
    # when the section identifier and the following stop agree.
    if target.count("（") + target.count("(") == 1 + target.count("）") + target.count(
        ")"
    ):
        for ref in re.finditer(
            r"\(Supplemen-?\s*tary Information section\s*(\{v\d+\})\.\s+[A-Z]", source
        ):
            key = ref[1]
            if source.count(key) == target.count(key) == 1 and re.fullmatch(
                r"\s*\d{1,3}[A-Z]", values.get(key, "")
            ):
                amended = re.sub(
                    r"([（(]补充(?:信息|材料)第\s*" + re.escape(key) + r"\s*节)(?=。)",
                    r"\1）",
                    target,
                )
                if amended != target:
                    target = amended
                    break
    target = normalize_formula_closers(source, target, values)
    return normalize_linear_thresholds(source, target, values)


def continued_note_fragment(head, body, remaining, opening, translated):
    """Keep a multi-sentence parenthesis open across a physical page edge."""
    if (
        re.fullmatch(r"\s*\(Note:\s*", head, re.I)
        and re.fullmatch(r"\s*[（(]注(?:意)?[：:]\s*", opening)
        and not re.search(r"[()（）]", body)
        and re.fullmatch(r"[^()（）]+[。！？][）)]", translated)
        and re.match(r"^\s*[A-Z][^()（）]{8,480}[.!?]\)", remaining)
    ):
        return translated[:-1]
    return translated


def normalize_overlap_definition(source, target, values):
    """Keep an explicit definition outside the list of applied operations."""
    token = r"\{v\d+\}"
    for match in re.finditer(
        rf"\boverlap between ({token}) before and after the application of ({token}),\s*"
        rf"({token}),\s*where\s+({token})\s+denotes\b",
        source,
        re.I,
    ):
        state, action, definition, identity = match.groups()
        if not re.search(r"≡|≜|:=", values.get(definition, "")) or any(
            source.count(t) != 1 or target.count(t) != 1 for t in match.groups()
        ):
            continue
        phrase = (
            r"("
            + re.escape(state)
            + r"\s*在(?:施加|应用)\s*"
            + re.escape(action)
            + r")\s*、\s*"
            + re.escape(definition)
            + r"\s*(?:之前(?:与|和)之后|前后)的重叠(?=，其中\s*"
            + re.escape(identity)
            + r")"
        )
        target = re.sub(phrase, lambda m: m[1] + "前后的重叠，即" + definition, target)
    return target


def align_square_lattice_terms(sources, targets, *, established=False):
    """Use one label for a square plaquette without conflating it with a unit cell."""
    if not established:
        established = any(
            re.search(
                r"\b(?:square plaquettes?|four qubits (?:in|on) (?:a|the) plaquette"
                r"|four qubits arranged in a 2\s*(?:×\s*2|\{v\d+\})\s*plaquette)\b",
                text,
                re.I,
            )
            for text in sources
        )
    if not established:
        return False
    term = re.compile(
        r"(?:晶格\s*)?(?:(?<![a-zA-Z])plaquettes?(?![a-zA-Z])|小?方格(?:单元)?|元胞面?|晶胞)"
    )
    for i, (original, result) in enumerate(zip(sources, targets, strict=True)):
        occurrences = len(re.findall(r"\bplaquettes?\b", original, re.I))
        if (
            occurrences
            and re.search(r"[\u3400-\u9fff]", result)
            and not re.search(r"\b(?:triangular|hexagonal|honeycomb)\b", original, re.I)
        ):
            # The same paragraph may also discuss a unit cell. Only the
            # unambiguous English word can be changed in that case.
            targets[i] = re.sub(
                r"(?:晶格\s*)?(?<![A-Za-z])plaquettes?(?![A-Za-z])", "方格单元", result
            )
        if (
            not occurrences
            or not re.search(r"[\u3400-\u9fff]", result)
            or re.search(
                r"\b(?:unit cells?|triangular|hexagonal|honeycomb)\b", original, re.I
            )
            or len(term.findall(result)) != occurrences
        ):
            continue
        targets[i] = term.sub("方格单元", result)
    return True


def align_wrapped_comparisons(sources, targets, paragraphs):
    """Repair the link between two independently translated caption columns."""
    for i, left in enumerate(sources[:-1]):
        if (
            paragraphs[i].region_kind != "figure_caption"
            or not re.search(r"\bis\s+(?:roughly|approximately|nearly)\s*$", left)
            or not re.search(r"[\u3400-\u9fff](?:大约|大致|近似)\s*$", targets[i])
        ):
            continue
        j = next(
            (k for k in range(i + 1, min(i + 4, len(sources))) if sources[k].strip()),
            None,
        )
        if j is None or paragraphs[j].region_kind != "figure_caption":
            continue
        a, b = paragraphs[i], paragraphs[j]
        if b.x0 < a.x1 or abs(a.y1 - b.y1) > a.size:
            continue
        source = re.match(
            r"\s*the same for ([^,.;]{2,108}),\s*(?:yet|but)\s+[^.]{2,65}\bis not\.",
            sources[j],
        )
        translated = re.match(
            r"\s*对于([^，。]{1,78})，情况也?相同，但([^，。]+)并非如此。", targets[j]
        )
        if source and translated:
            markers = _FORMULA_PLACEHOLDER_RE.findall(source[1])
            if len(markers) >= 2 and markers == _FORMULA_PLACEHOLDER_RE.findall(
                translated[1]
            ):
                targets[i] = re.sub(r"(?:大约|大致|近似)\s*$", "", targets[i])
                targets[j] = (
                    f"在{translated[1]}下近似相同，但{translated[2]}则不同。"
                    + targets[j][translated.end() :]
                )


def normalize_project_names(source, target, values):
    """Keep a resource's expansion intact and its replacement direction explicit."""
    token = r"\{v\d+\}"
    for m in re.finditer(rf"({token})\s+\(({token})\s+({token})\)", source):
        label, first, last = m.groups()
        if (
            not re.fullmatch(r"[A-Z]{3,12}", values.get(label, ""))
            or not re.fullmatch(
                r"(?:[A-Z][A-Za-z-]+ +){2,6}(?:of|for|on|in)", values.get(first, "")
            )
            or not re.fullmatch(
                r"[A-Z][A-Za-z-]+(?: +[A-Z][A-Za-z-]+){1,5}", values.get(last, "")
            )
            or any(source.count(k) != 1 for k in m.groups())
            or first in target
            or target.count(last) != 1
            or target.count(label) != 1
        ):
            continue
        pattern = (
            re.escape(label)
            + r"\s*[（(][^{}()（）。，]{0,25}"
            + re.escape(last)
            + r"[^{}()（）。，]{0,25}[)）]"
        )
        target = re.sub(pattern, lambda _: f"{label}（{first} {last}）", target)
    for m in re.finditer(
        rf"({token})\s+has\s+been\s+superseded\s+by\s+({token})\s+\(({token}),", source
    ):
        previous, name, acronym = m.groups()
        if (
            not re.fullmatch(r"[A-Z]{2,12}", values.get(previous, ""))
            or not re.fullmatch(
                r"[A-Z][a-z]+(?: +[A-Za-z-]+){2,10}", values.get(name, "")
            )
            or not re.fullmatch(r"[A-Z]{2,12}\)", values.get(acronym, ""))
            or any(source.count(k) != 1 or target.count(k) != 1 for k in m.groups())
        ):
            continue
        phrase = (
            re.escape(previous)
            + r"\s*已被\s*"
            + re.escape(name)
            + r"\s*[（(]"
            + re.escape(acronym)
        )
        target = re.sub(phrase + r"(?=[，,]由)", lambda hit: hit[0] + "取代", target)
    return target


def normalize_circuit_family(source: str, target: str) -> str:
    """Restore the source's coined name when a translated noun was invented."""
    if re.search(r"\bqudits?\b", source, re.I) and not re.search(
        r"\bqubits?\b", source, re.I
    ):
        # A d-level system is not limited to the two levels of a qubit.
        target = re.sub(r"量子多能级系统|量子比特|量子位(?:元)?(?!移)", "qudit", target)
        target = re.sub(r"\bqudit(?=\{v\d+\})", "qudit ", target)
        target = re.sub(r"(?<=[\u3400-\u9fff])qudit(?=\{v\d+\})", "qudit ", target)
    if re.search(r"\b(?:fluxonium|ﬂuxonium)s?\b", source, re.I):
        # Fluxonium is a circuit family. A flux quantum and a flux qubit
        # have different meanings and must keep their own terminology.
        target = re.sub(
            r"(?<!磁)通量子(?=量子比特|量子位|器件|电路|比特)", "fluxonium", target
        )
        if re.search(r"\b(?:two|both) (?:fluxonium|ﬂuxonium)s\b", source, re.I):
            target = re.sub(r"(?<=两个)通量子(?!\s*磁通)", "fluxonium", target)
    if (
        re.search(r"\bairbridges?\b", source, re.I)
        and re.search(
            r"\b(?:resonators?|CPW|microwave|transmission line)\b", source, re.I
        )
        and re.search(r"[\u3400-\u9fff]", target)
    ):
        target = re.sub(
            r"(?<![a-zA-Z0-9_/.-])airbridges?(?![a-zA-Z0-9_/-])", "空气桥", target
        )
    if (
        "fluxoinum" in target
        and re.search(r"\bfluxoinum\b", source)
        and re.search(r"\bfluxonium\s+(?:qubits?|states?|anharmonicity)\b", source)
    ):
        target = re.sub(r"(?<![A-Za-z])fluxoinum(?![A-Za-z])", "fluxonium", target)
    if "跨蒙" not in target or "跨蒙" in source:
        return target
    invented = re.compile(r"跨蒙(?=量子(?:比特|位元))")
    latin = re.compile(r"(?<![A-Za-z])transmons?(?![A-Za-z])", re.I)
    if len(latin.findall(source)) != len(invented.findall(target)) + len(
        latin.findall(target)
    ):
        return target
    return invented.sub("transmon", target)


def normalize_list_cross_reference(source: str, target: str) -> str:
    """Drop a stray prose closer between a complete list and a separate aside.

    Check the same list, trailing cross-reference, and unmatched delimiter on
    both sides. Even a single formula or an incomplete sentence can supply
    an opener on a different line, so leave those cases alone.
    """
    if re.search(r"\]\)\s*,", source):
        orphan = re.search(
            r"(?P<ref>\[\d+(?:[,–-]\s*\d+)*\])\)\s*,\s*(?:and|but|which|while)\s+",
            source,
        )
        if orphan:
            label = orphan["ref"]
            match = re.search(
                re.escape(label) + r"\s*([)）])\s*[,，](?:并|且|但|其|这|而)", target
            )
            if match and source.count(label) == target.count(label) == 1:
                src_clause = source[: orphan.start()].rsplit(". ", 1)[-1]
                dst_clause = target[: match.start()].rsplit("。", 1)[-1]
                if (
                    re.match(r"^[A-Z][a-z]+\s", src_clause.lstrip())
                    and len(src_clause.split()) >= 7
                    and len(re.findall(r"[\u3400-\u9fff]", dst_clause)) >= 7
                    and not re.search(r"[{}()（）]", src_clause + dst_clause)
                    and source.count(")") == source.count("(") + 1
                    and target.count(")") + target.count("）")
                    == target.count("(") + target.count("（") + 1
                ):
                    return target[: match.start(1)] + target[match.end(1) :]
    if not re.search(r"\)\s*\(see\s+", source, re.I):
        return target
    match = re.search(
        r",\s+including\s+[^(){}.!?]{4,350},\s+and\s+[\w -]{2,90}"
        r"(?P<orphan>\))\s*\(see\s+(?P<kind>Appendix|Section)\s+(?P<ref>[A-Z]|\d+)\)\.",
        source,
        re.I,
    )
    if match is None:
        return target
    boundary = source.rfind(". ", 0, match.start())
    if "{v" in source[boundary + 2 if boundary >= 0 else 0 : match.end()]:
        return target
    kind = "附录" if match["kind"].lower() == "appendix" else "节"
    translated = re.search(
        r"包括[^()（）{}。！？]{3,300}(?:以及|和|及|、)[^()（）{}。！？]{2,70}"
        r"(?P<orphan>[)）])\s*[(（]参?见\s*"
        + kind
        + r"\s*"
        + re.escape(match["ref"])
        + r"[）)]\s*。",
        target,
    )
    if not translated:
        return target
    for text, hit in ((source, match), (target, translated)):
        depth = 0
        for i, ch in enumerate(text):
            if i == hit.start("orphan"):
                if depth:
                    return target
                continue
            depth += int(ch in "(（") - int(ch in ")）")
            if depth < 0:
                return target
        if depth:
            return target
    return target[: translated.start("orphan")] + target[translated.end("orphan") :]


def normalize_panel_closers(source, target, values):
    """Remove an extra bracket when a figure panel already supplies it."""
    if "]" not in target and "］" not in target:
        return target
    if _FORMULA_PLACEHOLDER_RE.findall(source) != _FORMULA_PLACEHOLDER_RE.findall(
        target
    ):
        return target
    candidate = target
    for reference in re.finditer(
        r"\[\s*Fig(?:ure)?\.\s*(\d{1,3})\s*(\{v\d+\})(?!\s*[\]］])", source, re.I
    ):
        number, token = reference.groups()
        if source.count(token) == target.count(token) == 1 and re.fullmatch(
            r"\([a-zA-Z]\)\](?:[.,]\d+(?:,\d+)*)?", values.get(token, "")
        ):
            candidate = re.sub(
                r"([\[［]\s*图\s*" + number + r"\s*" + re.escape(token) + r")\s*[\]］]",
                r"\1",
                candidate,
            )
    if target == candidate:
        return target

    def balanced(text):
        depth = 0
        for c in _FORMULA_PLACEHOLDER_RE.sub(lambda m: values.get(m[0], ""), text):
            depth += int(c in "[［") - int(c in "]］")
            if depth < 0:
                return False
        return depth == 0

    return candidate if balanced(source) and balanced(candidate) else target


def normalize_formula_closers(source: str, target: str, values: dict[str, str]) -> str:
    """Drop only a proven duplicate prose parenthesis next to a protected glyph.

    The translation model may see an unmatched opening mark in prose but
    cannot see that the following formula already contains its closing mark.
    Only the renderer has all actual glyphs. A natural double closer, an
    incomplete source fragment, and balanced nested expressions stay intact.
    """
    if (
        source == target
        or "{v" not in source
        or not re.search(r"\}[ \t]*[（(）)]|[)）][ \t]*\{v\d+\}|\}上的撇号", target)
        or not re.search(r"[\u3400-\u9fff]", target)
    ):
        return target
    markers = _FORMULA_PLACEHOLDER_RE.findall(source)
    if (
        not markers
        or markers != _FORMULA_PLACEHOLDER_RE.findall(target)
        or len(markers) != len(set(markers))
    ):
        return target
    if any(token not in values for token in markers):
        return target

    def balance(text):
        expanded = _FORMULA_PLACEHOLDER_RE.sub(lambda m: values[m[0]], text)
        depth = 0
        for c in expanded:
            depth += int(c in "(（") - int(c in ")）")
            if depth < 0:
                return False
        return depth == 0

    if not balance(source) or balance(target):
        return target
    # An opaque formula can already contain both a closing delimiter
    # and the sentence stop followed by a raised reference number.
    for aside in re.finditer(
        r"\((?:i\.e\.|e\.g\.),?\s*(\{v\d+\})\s+[A-Z][a-z]+\b", source
    ):
        token = aside[1]
        if re.fullmatch(r"[^()（）]{1,90}\)\.\d{1,3}", values[token]):
            fixed = re.sub(r"(" + re.escape(token) + r")\s*[)）]。", r"\1", target)
            if fixed != target and balance(fixed):
                return fixed
    for prime in re.finditer(r"\bPrimes?\s*\((\{v\d+\})\s+in the axes\b", source, re.I):
        mark = prime[1]
        if values[mark] not in {"′)", "(cid:48))"}:
            continue
        amended = re.sub(
            r"(坐标轴)中" + re.escape(mark) + r"(上的撇号)", r"\1\2（" + mark, target
        )
        if balance(amended):
            return amended
    # A wrapped equation can start with a literal "(1" just before two
    # protected runs, e.g. a minus sign and "x)=(1-y)(1-z)". Only that
    # exact pair, including the source's closing relation, disambiguates
    # the literal from a parenthesized equation number.
    for match in re.finditer(
        r"[（(]\s*(\d+(?:\.\d+)?)\s*(\{v\d+\})\s*(\{v\d+\})", source
    ):
        number, operator, term = match.groups()
        if values[operator].strip() not in {"+", "−", "-", "×", "÷", "/"}:
            continue
        if not re.match(r"[^()（）=]{1,80}[)）]\s*(?:=|≈|≤|≥)", values[term]):
            continue
        repaired = re.sub(
            r"([（(]\s*"
            + re.escape(number)
            + r")\s*[)）](?=\s*"
            + re.escape(operator)
            + r"\s*"
            + re.escape(term)
            + r")",
            r"\1",
            target,
        )
        if balance(repaired):
            return repaired
    eligible = set()
    starts = set()
    for m in _FORMULA_PLACEHOLDER_RE.finditer(source):
        value = values[m[0]].rstrip()
        # Set membership can open a qualifier after the name of the
        # operator, with a closing mark after its identity definition.
        if (
            re.search(r"\(\s*[∈∉]\s*\{[^{}]{1,160}\}\s*[,，]$", value)
            and value.count("(") == value.count(")") + 1
            and re.match(
                r"\s+where\s+\{v\d+\}\s+(?:is|denotes)\s+[^()]{2,64}\)",
                source[m.end() :],
            )
        ):
            starts.add(m[0])
        if (
            value.endswith((")", "）"))
            and value.count(")") + value.count("）")
            == 1 + value.count("(") + value.count("（")
            and not re.match(r"\s*[)）]", source[m.end() :])
        ):
            eligible.add(m[0])
        # An inline expression can *start* the aside, with the final
        # parenthesis after a condition. Keep any nested source pairs.
        if (
            value.startswith(("(", "（"))
            and value.count("(") + value.count("（") == 1
            and not re.search(r"[）)]", value)
            and not re.search(r"[（(]\s*$", source[: m.start()])
            and re.match(
                r"\s+(?:with(?:out)?|at|for|if|when|in|under|before|after)\b[^()。!?]{1,160}\)",
                source[m.end() :],
                re.I,
            )
        ):
            starts.add(m[0])
    candidate = re.sub(
        r"(\{v\d+\})[ \t]*[)）]", lambda m: m[1] if m[1] in eligible else m[0], target
    )
    if balance(candidate):
        return candidate
    candidate = re.sub(
        r"(\{v\d+\})[ \t]*[（(](?=[\u3400-\u9fff])",
        lambda m: m[1] if m[1] in starts else m[0],
        candidate,
    )
    return candidate if balance(candidate) else target


def normalize_measurement_closers(
    source: str, target: str, values: dict[str, str]
) -> str:
    """Drop a proven duplicate closer after a unit or explicitly defined short title."""
    if not any(value.endswith(")") for value in values.values()):
        return target

    def balance(text):
        depth = minimum = 0
        expanded = _FORMULA_PLACEHOLDER_RE.sub(lambda m: values.get(m[0], ""), text)
        for char in expanded:
            depth += int(char in "(（") - int(char in ")）")
            minimum = min(minimum, depth)
        return minimum, depth

    low, final = balance(target)
    if final >= 0 or low != final or balance(source) != (0, 0):
        return target
    candidate = target
    for short in re.finditer(
        r"\((?:1[0-9]{3}|20\d\d)[,;]\s*(?:hereafter|henceforth)\s+(?P<token>\{v\d+\})"
        r"(?!\s*[)）])",
        source,
        re.I,
    ):
        token = short["token"]
        if (
            re.fullmatch(r"[A-Z]{2,12}\)", values.get(token, ""))
            and source.count(token) == candidate.count(token) == 1
        ):
            candidate = re.sub(re.escape(token) + r"[ \t]*[)）]", token, candidate)
    for match in measured_quantity_matches(source, values):
        token = match["token"]
        if (
            not values[token].endswith(")")
            or source.count(token) != 1
            or candidate.count(token) != 1
            or re.match(r"\s*[)）]", source[match.end() :])
        ):
            continue
        candidate = re.sub(re.escape(token) + r"[ \t]*[)）]", token, candidate)
    return candidate if balance(candidate) == (0, 0) else target


def _linear_thresholds(source, values):
    """Identify a range constraint on the independent variable of a linear trend."""
    token = r"\{v\d+\}"
    for match in re.finditer(
        rf"\blinear increase of\s+(?P<y>{token})\s+with\s+(?P<x>{token})"
        rf"\s+for\s+(?P<bound>{token})\s+(?P<unit>[npμµm]?s|[kMG]?Hz|[mμ]?V)\b",
        source,
    ):
        y, x, bound, unit = match.groups()
        variable = values.get(x, "").strip()
        if (
            values.get(y)
            and len({y, x, bound}) == 3
            and re.fullmatch(r"[a-zA-Zα-ωΑ-Ω](?:_\{?\w{1,8}\}?)?", variable)
            and re.fullmatch(
                re.escape(variable) + r"\s*[<>≤≥]\s*[+-]?\d+(?:\.\d+)?",
                values.get(bound, "").strip(),
            )
        ):
            yield y, x, bound, unit


def normalize_linear_thresholds(source, target, values):
    """An inequality describes the range of the fit, not elapsed time."""
    if "持续" not in target:
        return target
    for y, x, bound, unit in _linear_thresholds(source, values):
        if any(t.count(k) != 1 for t in (source, target) for k in (y, x, bound)):
            continue
        trend = re.escape(y) + r"\s*随\s*" + re.escape(x) + r"\s*线性(?:增加|增长|增大)"
        target = re.sub(
            "("
            + trend
            + r")[，,]\s*持续\s*("
            + re.escape(bound)
            + r"\s*"
            + unit
            + r")(?![A-Za-z])",
            r"当\2时，\1",
            target,
        )
    return target


def reordered_measurement_groups(source, target, values):
    """Yield only locally verified groups whose Chinese roles remain explicit.

    The measurement and its operands must match independently. An unlabelled
    permutation or a changed identifier is not sufficient evidence.
    """
    token = r"\{v\d+\}"
    # The distance can precede the scaling law in Chinese. Require
    # explicit roles, direction of change and the exact two references.
    for m in re.finditer(
        rf"\blogi-?\s*cal errors can be exponentially suppressed as\s+({token})"
        rf"\s+by increas-?\s*ing code distance\s+({token})",
        source,
        re.I,
    ):
        law, distance = m.groups()
        if re.fullmatch(r"[a-zA-Z]", values.get(distance, "")) and re.search(
            r"(?:通过|藉由)增加(?:编码距离|码距)\s*"
            + re.escape(distance)
            + r"\s*[，,]\s*逻辑错误可(?:以)?按\s*"
            + re.escape(law)
            + r"\s*指数级(?:地)?(?:受到)?抑制",
            target,
        ):
            yield (law, distance), (distance, law)
    # "a rotation on the transition" permits the transition before
    # the rotation axis in Chinese, with the same local pair and verb.
    for m in re.finditer(
        rf"({token})\s*rotation on the ({token}) transition\b",
        source,
        re.I,
    ):
        axis, transition = m.groups()
        negative = re.search(
            r"\bnegative(?:\[\[PDF2ZH_ITALIC_\d+_END\]\])?\s*$",
            source[: m.start()],
            re.I,
        )
        sign = (
            r"(?:\[\[PDF2ZH_ITALIC_\d+_BEGIN\]\])?负(?:方向|向|的)?"
            r"(?:\[\[PDF2ZH_ITALIC_\d+_END\]\])?\s*"
            if negative
            else ""
        )
        if (
            re.fullmatch(r"[xyz][ˆ̂]-?", values.get(axis, ""))
            and re.fullmatch(r"\|\d⟩↔\|\d⟩", values.get(transition, ""))
            and re.search(
                r"(?:在|对)\s*"
                + re.escape(transition)
                + r"\s*跃迁(?:上)?(?:施加|执行|进行)(?:一次)?\s*"
                + sign
                + re.escape(axis)
                + r"\s*旋转",
                target,
            )
        ):
            yield (axis, transition), (transition, axis)
    # Chinese puts the time clause before the state of a qubit.
    # Verify the pulse number and value, ket, and exact subsystem in
    # that order. An arbitrary operand swap still fails.
    for m in re.finditer(
        rf"({token}) is in ({token}) when the (first|second|third) ({token}) pulse is applied\b",
        source,
    ):
        system, state, ordinal, pulse = m.groups()
        number = {"first": "一", "second": "二", "third": "三"}[ordinal]
        if (
            re.fullmatch(r"q(?:_\{[A-Za-z0-9]+\})?", values.get(system, ""))
            and re.fullmatch(r"(?:[|∣][012]+[⟩〉]|j[012]+i)", values.get(state, ""))
            and re.fullmatch(r"(?:π|π/2)", values.get(pulse, ""))
            and re.search(
                r"施加第"
                + number
                + r"个\s*"
                + re.escape(pulse)
                + r"\s*脉冲时[，,]\s*"
                + re.escape(system)
                + r"\s*处于\s*"
                + re.escape(state),
                target,
            )
        ):
            yield (system, state, pulse), (pulse, system, state)
    # A code parameter triple may be split at the first thin space.
    # Chinese puts "in Fig. ..." before the group. Keep each literal
    # block size attached to its own dimension and distance, and allow
    # only the matching figure label to cross the intact group.
    if "[[" in source and "Fig." in source and "图" in target:
        part = rf"\[\[(\d+),\s*({token})"
        for match in re.finditer(
            rf"{part}(?:\s+and\s+{part})?(?:\s+codes?)?\s+in\s+Fig\.\s*({token})",
            source,
        ):
            size, first, other, second, figure = match.groups()
            group = (first, second) if second else (first,)
            if not re.fullmatch(r"\d+[a-z]?", values.get(figure, "")) or not all(
                re.fullmatch(r"\d+,\s*\d+\]\]", values.get(t, "")) for t in group
            ):
                continue
            pattern = (
                r"图\s*"
                + re.escape(figure)
                + r"\s*中(?:的)?\s*\[\["
                + size
                + r",\s*"
                + re.escape(first)
            )
            if second:
                pattern += (
                    r"\s*(?:和|与|及)\s*\[\[" + other + r",\s*" + re.escape(second)
                )
            if re.search(pattern + r"\s*(?:编|纠错)?码", target):
                yield (*group, figure), (figure, *group)
    # Two occurrences of the same variable can trade positions when
    # the range qualifier precedes the measured linear relationship.
    for m in re.finditer(
        rf"\blinear in ({token}) throughout the range of ({token}) measured\b",
        source,
    ):
        variable, span = m.groups()
        if (
            values.get(variable) == values.get(span)
            and re.fullmatch(r"[A-Za-zα-ω]", values.get(variable, ""))
            and re.search(
                r"在(?:整个|测得的)\s*"
                + re.escape(span)
                + r"\s*(?:测量|整个)范围内[，,][^。，{}]{1,20}(?:随|与)\s*"
                + re.escape(variable)
                + r"\s*(?:变化)?(?:近似|近乎|几乎)?呈线性",
                target,
            )
        ):
            yield (variable, span), (span, variable)
    # A Chinese description often puts the independent variable first.
    # Require the same monotonic direction, operands, and physical roles.
    for m in re.finditer(
        rf"\ba (?P<change>decrease|increase) in separation between "
        rf"(?P<a>{token}) and (?P<b>{token}) with increasing (?P<x>{token})",
        source,
    ):
        change, a, b, x = m.groups()
        direction = (
            r"(?:减小|缩小|减小了)" if change == "decrease" else r"(?:增大|增加)"
        )
        if (
            values.get(a)
            and values.get(b)
            and values.get(x)
            and len({values[a], values[b], values[x]}) == 3
            and re.search(
                r"随着?\s*"
                + re.escape(x)
                + r"\s*(?:的)?(?:增加|增大|升高)[，,]\s*"
                + re.escape(a)
                + r"\s*(?:与|和)\s*"
                + re.escape(b)
                + r"\s*之间的(?:间隔|间距|距离|频率间隔)"
                + direction,
                target,
            )
        ):
            yield (a, b, x), (x, a, b)
    for m in re.finditer(
        rf"\ban additional ({token}) gate applied to qubit ({token})\b", source
    ):
        gate, qubit = m.groups()
        if (
            re.fullmatch(r"[A-Z]|Q(?:_\{?\d+\}?|\d+)", values.get(qubit, ""))
            and re.match(r"^[XYZH](?:\b|_)", values.get(gate, ""))
            and re.search(
                r"(?:对量子比特\s*"
                + re.escape(qubit)
                + r"\s*施加(?:一个)?额外的\s*"
                + r"|施加到量子比特\s*"
                + re.escape(qubit)
                + r"\s*的额外\s*)"
                + re.escape(gate)
                + r"\s*门",
                target,
            )
        ):
            yield (gate, qubit), (qubit, gate)
    for m in re.finditer(
        rf"\bCalculated total (?P<axis>[XYZ]{{2}})[ -]interaction rate (?P<rate>{token}) "
        rf"for a fixed drive amplitude \((?P<amp>{token}) (?P<unit>[kMG]?Hz)\)",
        source,
    ):
        axis, rate, amp, unit = m.groups()
        if re.search(
            r"(?<!非)(?:在)?固定驱动(?:幅度|振幅)\s*[(（]"
            + re.escape(amp)
            + r"\s*"
            + unit
            + r"[)）]\s*(?:下|时)计算(?:得到|出)的总\s*"
            + axis
            + r"\s*相互作用(?:速率|率)(?:为)?\s*"
            + re.escape(rate),
            target,
        ):
            yield (rate, amp), (amp, rate)
    # Chinese commonly places the physical mechanism before the gate
    # construction. The two gates and the two state roles must be explicit
    # on each side. The gate names themselves also need source font evidence.
    for m in re.finditer(
        rf"\bgeneralize the C(?P<base>{token}) gate to a C(?P<result>{token}) gate"
        rf"(?: on our device)? by exploiting near-resonant inter(?:-\s*)?actions "
        rf"of the (?P<a>{token}) and (?P<b>{token}) states\s*"
        rf"(?:\[\d+(?:\s*[,–-]\s*\d+)*\])?,\s*i\.e\.,\s*(?P<condition>{token})",
        source,
        re.I,
    ):
        base, result, a, b, condition = m.groups()
        if values.get(base) != "Z" or not re.fullmatch(
            r"Z_(?:\{[φϕθ]\}|[φϕθ])", values.get(result, "")
        ):
            continue
        if re.search(
            r"利用\s*"
            + re.escape(a)
            + r"\s*态\s*(?:与|和)\s*"
            + re.escape(b)
            + r"\s*态(?:之间)?的近共振相互作用\s*(?:\[\d+(?:\s*[,–-]\s*\d+)*\])?[，,]\s*即\s*"
            + re.escape(condition)
            + r"\s*[，,]\s*将(?:器件上的)?\s*C"
            + re.escape(base)
            + r"\s*门推广(?:为|到)\s*C"
            + re.escape(result)
            + r"\s*门",
            target,
        ):
            yield (base, result, a, b, condition), (a, b, condition, base, result)
    for y, x, bound, unit in _linear_thresholds(source, values):
        if re.search(
            r"(?:当|对于|在)\s*"
            + re.escape(bound)
            + r"\s*"
            + unit
            + r"\s*(?:时|的情况)?[，,]\s*"
            + re.escape(y)
            + r"\s*随\s*"
            + re.escape(x)
            + r"\s*线性(?:增加|增长|增大)",
            target,
        ):
            yield (y, x, bound), (bound, y, x)
    for m in re.finditer(
        rf"(?<!\d)(?P<lo>\d)\s*(?P<edge>{token})\s*(?P<hi>\d)\s*(?P<ket>{token})"
        rf"\s+transition frequencies of\s+(?P<ids>{token}(?:,\s*{token}){{0,4}},?\s+and\s+{token})",
        source,
        re.I,
    ):
        ids = tuple(_FORMULA_PLACEHOLDER_RE.findall(m["ids"]))
        if (
            "↔" not in values.get(m["edge"], "")
            or not re.fullmatch(
                r"(?:j\s*i|[|∣]\s*[⟩〉>])", values.get(m["ket"], "").strip()
            )
            or any(
                not re.fullmatch(r"Q(?:_\{\d+\}|_?\d+)", values.get(i, "")) for i in ids
            )
            or len(set(values[i] for i in ids)) != len(ids)
        ):
            continue
        ordered = r"\s*(?:和|及|与|、|以及|與)\s*".join(map(re.escape, ids))
        transition = (
            re.escape(m["lo"])
            + r"\s*"
            + re.escape(m["edge"])
            + r"\s*"
            + re.escape(m["hi"])
            + r"\s*"
            + re.escape(m["ket"])
        )
        if re.search(
            ordered + r"\s*的\s*" + transition + r"\s*(?:跃迁频率|躍遷頻率)", target
        ):
            pair = (m["edge"], m["ket"])
            yield pair + ids, ids + pair
    for m in re.finditer(
        rf"\bMeasured\s+(?P<value>{token})\s+on\s+(?P<device>transmon\s+[A-Z])"
        rf"\s*(?:\[[^\[\]{{}}]{{1,90}}\])?,\s+after applying (?:the indicated )?pairs of\s+"
        rf"(?P<first>{token})\s+and\s+(?P<second>{token})\s+rotations to the ground state\b",
        source,
    ):
        first, second = m["first"], m["second"]
        if not all(
            re.fullmatch(r"π(?:/[2-9])?", values.get(k, "")) for k in (first, second)
        ):
            continue
        if re.search(
            r"基态[^。；{}\n]{0,15}(?:施加|应用)[^。；{}\n]{0,10}"
            + re.escape(first)
            + r"\s*(?:和|与|及)\s*"
            + re.escape(second)
            + r"\s*旋转对(?:之)?后[，,]\s*测得\s*"
            + re.escape(m["device"])
            + r"\s*上的\s*"
            + re.escape(m["value"]),
            target,
        ):
            yield (m["value"], first, second), (first, second, m["value"])


def chronological_measurement_pair(
    source: str, target: str, values: dict[str, str], later: str, earlier: str
) -> bool:
    """Prove an adjacent 'B after A' -> '先 A 再 B' clause reversal.

    Each amount must move as a whole with the original placeholder,
    identifier and duration. Neither a naked number nor a generic change
    of word order provides sufficient evidence.
    """
    if any(source.count(v) != 1 or target.count(v) != 1 for v in (later, earlier)):
        return False
    bound = measurement_bindings(source, values)
    if {later, earlier} - {key[0] for key in bound}:
        return False
    if not bound <= measurement_bindings(target, values):
        return False
    source_marks = {m["token"]: m for m in _QUANTITY_TOKEN.finditer(source)}
    target_marks = {m["token"]: m for m in _QUANTITY_TOKEN.finditer(target)}
    for token in (earlier, later):
        src, dst = source_marks[token], target_marks[token]
        detail = re.match(
            r"\s*([A-Za-z][A-Za-z0-9-]{1,26})\s+for\s+(\d+(?:\.\d+)?)\s*(h|min|s)\b",
            source[src.end() :],
        )
        if not detail or not re.match(
            rf"\s*{re.escape(detail[1])}(?![A-Za-z0-9-])[\u3400-\u9fff ]{{0,12}}"
            rf"{re.escape(detail[2])}\s*{detail[3]}(?![A-Za-z])",
            target[dst.end() :],
        ):
            return False
    forward = source[source_marks[later].end() : source_marks[earlier].start()]
    reverse = target[target_marks[earlier].end() : target_marks[later].start()]
    return bool(
        re.fullmatch(r"[^{}();,\n]{1,55}\bafter\b[^{}();,\n]{1,45}", forward)
        and re.fullmatch(
            r"[^{}()（）；。！？\n]{1,50}(?:后|後|再|然后|然後)[^{}()（）；。！？\n]{0,15}",
            reverse,
        )
        and not re.search(r"之前|此前|先前|before", reverse)
    )


def is_measurement_gap(text: str, following: str) -> bool:
    """Recognize a literal sample/quantity between two protected glyph runs.

    The unit can be in the next run. In that case require the actual Unicode
    content of that run rather than treating a bare number as unit evidence.
    """
    value = re.fullmatch(
        r"\s*(?:\)\s*,\s*)?(?:\([ivxl]{1,5}\)\s*)?"
        r"[A-Z]{2,8}(?:-[A-Z][a-z]?[A-Z]{1,6}s?)?\s*\(\s*"
        r"\d+(?:\.\d+)?\s*(?P<unit>(?:U\s+)?[nmμµu]?(?:L|M|mol|g|s|Hz))?"
        r"\s*(?P<end>\)\s*[,;]?)?\s*",
        text,
    )
    if not value:
        return False
    if value["end"]:
        return bool(value["unit"])
    if value["unit"]:
        return bool(re.match(r"(?:\^\{)?[−-]1", following))
    return bool(
        re.fullmatch(r"[nmμµu]?(?:L|M|mol|g|s|Hz)(?:\)\s*(?:[+,;])?)?", following)
    )


def is_math_expression_only(text: str) -> bool:
    """Recognize a closed mathematical operator expression around PDF formulas."""
    if re.fullmatch(
        r"\s*(?:\([ivxl]{1,6}\)\s*\{v\d+\}\s*,\s*\{v\d+\}\s*,\s*" r"\{v\d+\}[.;]?\s*)+",
        text,
    ):
        # A coordinate triplet labelled with a Roman numeral is data.
        return True
    number = r"[+−-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+−-]?\d+)?"
    unit = r"(?:[munpkMGTμµ]?(?:Hz|s|V|A|F|H|m|Ω|Ω|W|K)|eV|eÅ|%)"
    power = r"(?:\^?[+−-]?\d+|[²³])?"
    if re.fullmatch(
        rf"\s*{number}(?:\s*(?:±|–|-)\s*{number})?\s*{unit}{power}(?:/{unit}{power})?\s*",
        text,
    ):
        return True
    # A table may spell a subscript with an actual underscore in an ordinary
    # font (k_inact), then switch fonts for Ki and the units. This complete
    # symbol-only grammar also handles labels without any formula placeholder;
    # prose following the symbol must still be translated.
    symbol = r"[A-Za-zα-ωΑ-Ω]_(?:[A-Za-z]{1,12}|\d{1,3}|\{[A-Za-z0-9]{1,12}\})"
    atom = rf"(?:{symbol}|\{{\{{v\d+\}}\}}|\{{v\d+\}})"
    units = r"(?:\s*\(\s*(?:1/)?(?:[munpμ]?M[·*]?)?s(?:\^?-1)?\s*\))?"
    if re.search(symbol, text) and re.fullmatch(
        rf"\s*{atom}(?:\s*[/·*]\s*{atom})*{units}\s*", text
    ):
        return True
    if _FORMULA_PLACEHOLDER_RE.search(text) is None:
        return False
    visible = _FORMULA_PLACEHOLDER_RE.sub(" ", text)
    words = re.findall(r"[A-Za-z]+", visible)
    operators = {
        "sin",
        "cos",
        "tan",
        "cot",
        "sec",
        "csc",
        "arcsin",
        "arccos",
        "arctan",
        "atan",
        "asin",
        "acos",
        "sinh",
        "cosh",
        "tanh",
        "log",
        "ln",
        "exp",
        "sqrt",
        "min",
        "max",
        "det",
        "lim",
        "Tr",
        "tr",
        "Re",
        "Im",
        "rank",
        "diag",
        "sgn",
        "arg",
    }
    if not words or any(word not in operators for word in words):
        return False
    remaining = re.sub(r"[A-Za-z]+", "", visible)
    return re.search(r"[^\d\s.,;:()\[\]{}=+−\-–—±/×·*^_<>≤≥≈≃≡|]", remaining) is None


def is_reaction_condition_label(text: str) -> bool:
    """Keep a formula, numeric temperature, and duration as unchanged data.

    Scheme labels may leave only an element symbol visible beside a protected
    formula suffix. Require the complete three-field grammar; compound names,
    instructions and reaction prose still need translation.
    """
    label = re.sub(r"^\s*\((?:[ivxlcdm]+|\d{1,2})\)\s*", "", text)
    fields = re.split(r"\s*[,;]\s*", label.strip().rstrip(";, "))
    if len(fields) != 3:
        return False
    number = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)"
    protected_unit = r"(?:\{\{v\d+\}\}|\{v\d+\}|\[\[PDF2ZH_FLOW_\d+\]\])"
    if re.fullmatch(rf"{number}\s*(?:°\s*C|K|{protected_unit})", fields[1]) is None:
        return False
    if re.fullmatch(rf"{number}\s*(?:h|min|s)", fields[2]) is None:
        return False
    formula, protected = _FORMULA_PLACEHOLDER_RE.subn("", fields[0])
    formula, flow_guards = re.subn(r"\[\[PDF2ZH_FLOW_\d+\]\]", "", formula)
    if not formula.strip():
        return bool(protected or flow_guards)
    return bool(chemical_formula_elements(formula))


def is_assay_measurement_label(text: str) -> bool:
    """Recognize complete assay/PK symbol labels without accepting prose.

    Mixed-case registered assay names, cell-line identifiers and SI units are
    not untranslated words. Require an assay or measurement anchor and a closed
    vocabulary; labels containing e.g. 'mutant', 'inhibition' or 'solubility'
    remain translatable.
    """
    visible = _FORMULA_PLACEHOLDER_RE.sub(" ", text)
    # A column break can remove the hyphen from the registered assay name.
    # Normalize only the classification copy, never the rendered label.
    visible = re.sub(r"\b(ADP|CellTiter)\s+Glo\b", r"\1-Glo", visible)
    words = re.findall(r"[A-Za-zμµ][A-Za-z0-9μµ]*(?:[-_][A-Za-z0-9]+)*", visible)
    anchors = {
        "ADP-Glo",
        "CellTiter-Glo",
        "hPBMC",
        "PBMC",
        "Caco-2",
        "CTG",
        "IC",
        "IC50",
        "EC",
        "EC50",
        "CL",
        "Cl",
    }
    if not anchors.intersection(words):
        return False
    allowed = anchors | {
        "WRN",
        "BLM",
        "CTG",
        "MSI",
        "MSS",
        "MSI-H",
        "ADME",
        "PK",
        "H",
        "Mu",
        "R",
        "D",
        "Hep",
        "LM",
        "WB",
        "GSH",
        "PPB",
        "ER",
        "mL",
        "L",
        "min",
        "kg",
        "s",
        "h",
        "M",
        "mM",
        "μM",
        "µM",
        "nM",
        "pM",
    }
    if any(
        word not in allowed
        and re.fullmatch(
            r"(?:[A-Z]{2,6}\d{1,5}[A-Z]?|p\d{1,3}|[A-Z]\d{1,4}[A-Z])", word
        )
        is None
        for word in words
    ):
        return False
    remaining = re.sub(r"[A-Za-zμµ][A-Za-z0-9μµ]*(?:[-_][A-Za-z0-9]+)*", "", visible)
    return re.search(r"[^\d\s.,;:()\[\]{}=+−\-–—±/×·*^_<>≤≥%]", remaining) is None


def has_detached_norm_relation(source: str, target: str) -> bool:
    """Reject an isolated norm fragment after a translated sentence boundary.

    This checks the narrow signature of an incorrectly split ``w.r.t.`` clause,
    including cached results from older segmentation. It does not prescribe the
    Chinese wording or reject a norm that starts a complete target sentence.
    """
    relation = re.compile(
        r"\b(?:w\.\s*r\.\s*t\.|with\s+respect\s+to)\s+(?:the\s+)?"
        r"(?P<norm>\{\{v\d+\}\}|\{v\d+\})\s+norm\b",
        re.IGNORECASE,
    )
    for match in relation.finditer(source):
        token = re.escape(match.group("norm"))
        if re.search(
            r"[。！？.!?]\s*[（(]?\s*"
            + token
            + r"\s*(?:范数|範數)\s*[）)]?\s*[；;。.!?！？]",
            target,
        ):
            return True
    return False


def has_suspicious_physics_translation(source: str, target: str) -> bool:
    """Reject clear physics mistranslations or a lost population sensitivity.

    These checks reject a result for normal retranslation, never rewrite it.
    A physical context is required to avoid treating demographic populations as
    quantum state populations. The omitted quantity check uses a complete noun
    phrase and accepts the common Chinese variants, without prescribing syntax.
    """
    if "when the second" in source and re.search(
        r"\{v\d+\}位于\{v\d+\}当第二个\{v\d+\}脉冲施加时", target
    ):
        return True
    if re.search(
        r"exponentially suppressed as\s+\{v\d+\}\s+by increas-?\s*ing code distance",
        source,
    ) and re.search(r"指数级抑制[，,]\s*\{v\d+\}通过增加(?:编码距离|码距)", target):
        return True
    if re.search(r"\bflux\s+qubits?\b", source, re.I) and "磁通量比特" in target:
        return True
    if (
        re.search(r"\bplane[- ]breaking\s+packaging\b", source, re.I)
        and re.search(r"\b(?:qubits?|circuits?|interconnects?)\b", source, re.I)
        and re.search(r"平面破坏|破坏平面|平面断裂", target)
    ):
        return True
    if (
        re.search(r"\bboss\s+extruders?\b", source, re.I)
        and re.search(
            r"\b(?:align\w*|screws?|dowels?|spacers?|assembly|interposers?|"
            r"packag\w*|thermaliz\w*|mounted|attached|against)\b",
            source,
            re.I,
        )
        and re.search(r"凸台挤出[机器]", target)
    ):
        return True
    if re.search(
        r"\b(?:qubit|resonator|cavity)\s+Q(?:['’ʼ]|\{v\d+\})?s\b", source, re.I
    ) and re.search(r"(?:量子比特|谐振器|谐振腔|腔)(?:的)?数(?:量|目|为|达|在|从)", target):
        return True
    if re.search(
        r"\bman\.?\s*\(step\s+\d+\)\s*(?:\+|\{v\d+\})\s*auto\b", source, re.I
    ) and re.search(r"男性|男子|男人|人类", target):
        return True
    for area in re.finditer(r"\barea\s+(\{v\d+\})\s+of\b", source, re.I):
        if re.search(r"\bplott?\w*\b", source, re.I) and re.search(
            r"(?:函数|橫坐標|横坐标)\s*" + re.escape(area[1]), target
        ):
            return True
    for factor in re.finditer(
        r"\b(?:enhanced|increased|raised) by a factor of\s+(\{v\d+\}|\d+(?:\.\d+)?)",
        source,
        re.I,
    ):
        if re.search(
            r"(?:提高|增加|增大|增强|升高)了\s*" + re.escape(factor[1]) + r"\s*倍",
            target,
        ):
            return True
    for threshold in re.finditer(
        r"\brange of reasonable values\s+(\{v\d+\})", source, re.I
    ):
        if re.search(
            r"(?:平面|岛|区域)上(?:观测到|观察到|检测到|发现|出现)?\s*"
            + re.escape(threshold[1]),
            target,
        ):
            return True
    if re.search(
        r"\bwidth of a peak in\s+\{v\d+\}\s+vs\.?\s+(?:E-field|electric field)\b",
        source,
        re.I,
    ) and re.search(r"峰宽纳入\s*\{v\d+\}|将电场作为[^。]{0,30}判据", target):
        return True
    shift_citation = re.search(r"\bAC[- ]stark shift\s*(\{v\d+\})", source, re.I)
    if shift_citation:
        citation = target.find(shift_citation[1])
        # A multipart figure can discuss the shift in its heading and
        # again in several panels. Match the same mention as the source
        # before checking whether a sentence boundary separated the label.
        preceding = len(
            re.findall(r"\bAC[- ]stark shift\b", source[: shift_citation.start()], re.I)
        )
        shifts = list(
            re.finditer(
                r"(?:Stark|斯塔克)[^。！？；]{0,12}?(?:频移|頻移|位移)", target, re.I
            )
        )
        shift = shifts[min(preceding, len(shifts) - 1)] if shifts else None
        if (
            shift
            and citation > shift.end()
            and re.search(r"[。！？；]", target[shift.end() : citation])
        ):
            return True
    source = _strip_non_prose(source)
    target = _strip_non_prose(target)
    if re.search(r"\btrans[-\s]*mon\b", source, re.I) and re.search(
        r"跨能[级級]", target
    ):
        return True
    if (
        re.search(r"\bconnected\s+a\s+via\b", source, re.I)
        and re.search(r"\bor\s+b\s+via\b", source, re.I)
        and re.search(r"\b(?:figure|fig\.)\s+S?\d", source, re.I)
        and re.search(r"连接到\s*[abc](?![A-Za-z])", target)
    ):
        return True
    if (
        re.search(r"\bfluctuations of\b", source, re.I)
        and re.search(r"\btimes?\b", source, re.I)
        and re.search(
            r"\bfluc[-\s]*tuations were[^.]{0,100}\bfor the optimized E-field",
            source,
            re.I,
        )
        and re.search(
            r"优化(?:后的)?电场(?:的)?(?:波动|涨落)[^。]{0,20}(?:高|大|强)", target
        )
    ):
        return True
    if (
        re.search(r"\b(?:electric|E)[- ]fields?\b", source, re.I)
        and not re.search(r"\bmagnet\w*\b", source, re.I)
        and "磁场" in target
    ):
        return True
    for name in re.finditer(
        r"\b(?:fabricated|prepared|developed|proposed|reported|shown|demonstrated|built|designed|thesis|paper|work|study|book)\s+by\s+"
        r"(?P<name>(?:[A-Z]\.\s*){1,3}[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'’\-]{2,})",
        source,
    ):
        if re.sub(r"\s+", "", name["name"]) not in re.sub(r"\s+", "", target):
            return True
    if (
        re.search(r"\bshots?\b", source, re.I)
        and re.search(
            r"\b(?:qubit|quantum|TLS|circuits?|measurements?)\b", source, re.I
        )
        and re.search(r"射击|射擊", target)
    ):
        return True
    if re.search(
        r"loaded quality factor for all (?:four|\d+) electrodes", source, re.I
    ) and re.search(r"(?:四|4)\s*个电极[^。]{0,25}(?:均为|各为|分别为)", target):
        return True
    if (
        re.search(r"\bnear[- ]term\s+(?:quantum\s+)?processors?\b", source, re.I)
        and not re.search(r"\bproximal\b", source, re.I)
        and re.search(r"近(?:端|程)(?:量子)?(?:处理器|處理器)", target)
    ):
        return True
    if re.search(r"\bconstructive\s+interference\b", source, re.I) and re.search(
        r"建设性干涉|建設性干涉", target
    ):
        return True
    if not re.search(r"\bpopulation\b", source, re.IGNORECASE):
        return False
    physics = re.search(
        r"\b(?:qubits?|quantum|excited\s+states?|ground\s+states?|"
        r"conditional\s+phase|rabi|pulses?|gate\s+sets?|CZ)\b",
        source,
        re.IGNORECASE,
    )
    demographic = re.search(
        r"\b(?:human|people|census|demograph\w*|inhabitants?|residents?)\b",
        source,
        re.IGNORECASE,
    )
    if physics and not demographic and re.search(r"人口|种群|種群", target):
        return True
    return bool(
        physics
        and re.search(r"\bpopulation\s+sensitivity\b", source, re.IGNORECASE)
        and re.search(r"灵敏|靈敏|敏感|感度|敏度", target) is None
    )


def has_changed_numeric_citations(source: str, target: str) -> bool:
    """Keep bare numbered citations even when no ``Ref.`` label precedes them.

    Compare the cited numbers with multiplicity, accepting spacing, full-width
    punctuation, regrouping and equivalent short ranges. Opaque code, URLs and
    mathematics are outside this check. Visible numeric arrays are preserved
    by the same rule rather than being guessed to be bibliography references.
    """

    def numbers(text):
        text = unicodedata.normalize("NFKC", _strip_non_prose(text))
        result = Counter()
        for match in re.finditer(r"\[\s*(\d+(?:\s*[-–—,]\s*\d+)*)\s*\]", text):
            for part in match.group(1).split(","):
                bounds = re.split(r"\s*[-–—]\s*", part.strip())
                if len(bounds) == 2:
                    start, end = map(int, bounds)
                    if 0 <= end - start <= 1000:
                        result.update(range(start, end + 1))
                    else:
                        result.update([tuple(bounds)])
                else:
                    result.update([int(bounds[0])])
        return result

    source_numbers = numbers(source)
    if source_numbers != numbers(target):
        return True
    # Drug/compound labels are not bibliographic references. Only infer this
    # distinction when the source explicitly binds a parenthesized number to a
    # compound or a drug code in biomedical prose; an unbound bare number alone
    # is insufficient evidence. Genuine source citations with that number exempt
    # this narrow check, including bracketed ranges and explicit Ref./Reference.
    prose = unicodedata.normalize("NFKC", _strip_non_prose(source))
    translated = unicodedata.normalize("NFKC", _strip_non_prose(target))
    bound_compounds = set(
        re.findall(
            r"\b(?:compound|drug|inhibitor|ligand|molecule)\s*\(\s*(\d{1,3}[a-z]?)\s*\)",
            prose,
            re.I,
        )
    )
    if re.search(
        r"\b(?:compounds?|drugs?|inhibitors?|ligands?|molecules?)\b", prose, re.I
    ):
        bound_compounds.update(
            re.findall(
                r"\b[A-Z]{2,8}[-‐‑–—]?\d[A-Za-z0-9-]*\s*\(\s*(\d{1,3}[a-z]?)\s*\)",
                prose,
            )
        )
    explicit_references = {
        match["identifier"]
        for match in _SOURCE_CROSS_REFERENCE_RE.finditer(prose)
        if match["label"].casefold().startswith("ref")
    }
    for _, _, kind, identifiers, separators in _source_reference_groups(prose):
        if kind != "reference":
            continue
        explicit_references.update(identifiers)
        for left, right, relation in zip(identifiers, identifiers[1:], separators):
            if relation == "range" and left.isdecimal() and right.isdecimal():
                start, end = int(left), int(right)
                if 0 <= end - start <= 1000:
                    explicit_references.update(
                        str(number) for number in range(start, end + 1)
                    )
    for number in bound_compounds:
        if number in explicit_references or (
            number.isdecimal() and int(number) in source_numbers
        ):
            continue
        if re.search(
            rf"文[献獻]\s*[\[(]?\s*{re.escape(number)}(?![A-Za-z0-9])", translated
        ):
            return True
    return False


def has_reversed_not_only_condition(source: str, target: str) -> bool:
    """Reject an expanded condition translated as the excluded 'only' case.

    Restrict this to explicit when/if conditions and an affirmative Chinese
    only-case condition. Ordinary additive 'not only ... but also' paraphrases
    and target conditions that retain the negation remain valid.
    """
    if (
        re.search(
            r"\b(?:when|if)\s+not\s+only\b"
            r"(?:[^.!?]|\.(?=\s*[\[(\d])){1,600}?\bbut\b",
            _strip_non_prose(source),
            re.IGNORECASE,
        )
        is None
    ):
        return False
    for match in re.finditer(
        r"(?:在|当|當|如果|若)([^。！？;；]{0,120}?)(?:情况(?:下)?|情況(?:下)?|时|時)",
        _strip_non_prose(target),
    ):
        clause = match.group(1)
        if (
            re.search(r"(?:只|仅|僅)(?:仅|僅)?", clause)
            and re.search(r"不|非|除了|还|還|同时|同時|以及|而且", clause) is None
        ):
            return True
    return False


def has_incomplete_scientific_caption(source: str, target: str) -> bool:
    """Catch missing panel labels and a visibly omitted plotted quantity."""
    source = unicodedata.normalize("NFKC", source)
    caption = re.match(r"\s*fig(?:ure)?\.?\s*(?:\d+|\{v\d+\})\s*[.:]", source, re.I)
    if caption:
        # A legend's "fit (line)" describes how a fit is drawn. It does not
        # assert that the model is a straight line.
        if (
            re.search(r"\bfit\s*\(line\)", source, re.I)
            and not re.search(r"\b(?:straight|linear)\b", source, re.I)
            and re.search(
                r"拟合\s*[（(]\s*直线\s*[）)]|擬合\s*[（(]\s*直線\s*[）)]", target
            )
        ):
            return True
        panels = set(re.findall(r"\(([a-z])\)\s+[A-Z][a-z]", source))
        for panel in panels:
            if re.search(rf"[（(]\s*{panel}\s*[）)]|分图\s*{panel}\b", target) is None:
                return True
        bare_panels = set(re.findall(r"[.;]\s+([a-z])\s+(?=[A-Z][a-z])", source))
        if {"a", "b"} <= bare_panels:
            for panel in bare_panels:
                if re.search(rf"(?<![A-Za-z]){panel}(?![A-Za-z])", target) is None:
                    return True
    if re.search(r"\bone[- ]dimensional\s+cuts?\b", source, re.I):
        if (
            re.search(r"截线|截線|切线|切線|剖面|截面|切面|切片|剖线|剖線", target)
            is None
        ):
            return True
    if re.search(r"\barg\s*(?:\{\{v\d+\}\}|\{v\d+\})", source):
        if (
            re.search(r"(?<![A-Za-z])arg(?![A-Za-z])|辐角|輻角|幅角|相角", target)
            is None
        ):
            return True
    return False


def has_new_unbalanced_prose_parentheses(source: str, target: str) -> bool:
    """Reject newly unclosed prose parentheses, allowing inherited math splits."""

    def balance(text):
        text = unicodedata.normalize("NFKC", _strip_non_prose(text))
        return text.count("(") - text.count(")")

    before, after = balance(source), balance(target)
    return after > max(0, before) or after < min(0, before)


def _has_premature_sequence_result(source: str, target: str) -> bool:
    """Reject assigning a sequence-wide introduction to its first intermediate.

    Require named intermediate/final compound identifiers and explicit later
    steps in both languages. This does not prescribe where an overall summary
    belongs, or infer reaction mechanisms from compound names.
    """
    sequence = re.search(
        r"\bintroduced\s+(?:in|by|through|via)\s+(?:a|the)\s+sequence\s+of\b",
        source,
        re.I,
    )
    if sequence is None:
        return False
    tail = re.split(r"[.!?](?:\s|$)", source[sequence.end() :], maxsplit=1)[0]
    products = list(
        re.finditer(
            r"\bto\s+(?:give|afford|yield)\s+"
            r"(?:(?:the|a|an|intermediate|compound|scaffold|novel|target|product)\s+){0,5}"
            r"(?P<id>\d+[a-z]?)\b",
            tail,
            re.I,
        )
    )
    if len(products) < 2 or products[0]["id"] == products[-1]["id"]:
        return False
    if (
        re.search(r",|\band\b", tail[products[0].end() : products[-1].start()], re.I)
        is None
    ):
        return False
    intermediate = re.escape(products[0]["id"])
    final = re.escape(products[-1]["id"])
    early_result = re.search(
        r"(?:通过|通過|经|經|由)[^。；;!?]{1,80}(?:引入|引进|引進)"
        r"[^。；;!?]{0,100}(?:得到|获得|獲得|生成|制得)\s*"
        rf"{intermediate}(?![A-Za-z0-9])",
        target,
    )
    if early_result is None:
        return False
    if re.search(
        r"系列|序列|依次|先后|先後|[二三四两兩多]步|\d+\s*步", early_result[0]
    ):
        return False
    later = re.split(r"[。!?]", target[early_result.end() :], maxsplit=1)[0]
    return bool(
        re.search(r"随后|隨後|然后|然後|接着|接著|继而|繼而|再", later)
        and re.search(rf"(?<![A-Za-z0-9]){final}(?![A-Za-z0-9])", later)
    )


def _has_reversed_half_life_exception(source: str, target: str) -> bool:
    """Keep a measured half-life attached to the explicitly named exception."""
    for match in re.finditer(
        r"\bexcept\s+for\s+(?:compound\s+)?(?P<id>\d+[a-z]?)\s*,\s*"
        r"(?:the\s+)?half[-\s]life\s*(?:=\s*)?"
        r"(?P<value>\{\{?v\d+\}?\}|\d+(?:\.\d+)?)",
        source,
        re.I,
    ):
        wrong_scope = re.search(
            rf"除(?:化合物)?\s*{re.escape(match['id'])}(?![A-Za-z0-9])"
            rf"(?:以|之)?外\s*[,，]?\s*(?P<claim>[^。；;]{{0,120}}?"
            rf"半衰期[^。；;]{{0,50}}?{re.escape(match['value'])})",
            target,
        )
        if wrong_scope and not re.search(
            r"其(?!余|餘|他)|它|该化合物|該化合物|此化合物",
            wrong_scope["claim"],
        ):
            return True
    return False


def _has_invented_dioxane_addition(source: str, target: str) -> bool:
    """Reject turning an existing dioxane medium into a later addition step.

    Require the same explicit volume on both sides and a mixture/stirring
    clause. This does not infer order from unspecified solvents or quantities.
    """
    from pdf2zh.source_segmentation import scientific_sentence_parts

    for sentence in scientific_sentence_parts(source):
        if not re.search(r"\bwas\s+added\s+to\b", sentence, re.I):
            continue
        medium = re.search(
            r"\bin\s+dioxane\s*\((?P<volume>\d+(?:\.\d+)?)\s*(?P<unit>mL|L)\)"
            r"\s+and\s+(?:the\s+)?(?:resulting\s+)?mixture\s+(?:was\s+)?"
            r"(?:stirred|heated)\b",
            sentence,
            re.I,
        )
        if medium and re.search(
            r"(?:再|随后|隨後|然后|然後|接着|接著)\s*加入\s*"
            rf"(?:二氧六环|二氧六環|二氧杂环己烷|dioxane)\s*\(\s*"
            rf"{re.escape(medium['volume'])}\s*{re.escape(medium['unit'])}\s*\)",
            target,
            re.I,
        ):
            return True
    return False


def _has_omitted_permeability_improvement(source: str, target: str) -> bool:
    """Retain an observed permeability result, including in prose-gap retries.

    A numerical comparison may be split around protected measurements. The
    opening gap still contains the result predicate; translating it as only
    ``for`` loses that result. Compound labels also let a complete paragraph
    check the corresponding sentence instead of borrowing another improvement.
    """
    claims = re.finditer(
        r"\b(?:(?:significant|substantial|marked|dramatic|further)\s+)?"
        r"(?:improvement|increase)\s+in\s+(?:(?:passive|membrane)\s+)?"
        r"permeabil(?:-\s*)?ity\s+(?:was|is|has\s+been|had\s+been)\s+"
        r"(?:(?:also|clearly)\s+)?(?:observed|seen|found|achieved|demonstrated)\b",
        source,
        re.I,
    )
    quantity = r"(?:渗|滲|通)透(?:性|率|能力)?"
    improvement = r"(?:提高|提升|改善|增加|增强|增強|增大|升高|更高|更好|更佳)"
    result = re.compile(
        rf"{quantity}[^。；;!?]{{0,48}}?{improvement}|"
        rf"{improvement}[^。；;!?]{{0,48}}?{quantity}"
    )
    sentences = re.split(r"[。！？!?]|(?<=[A-Za-z)\]])\.(?:\s+|$)", target)
    for claim in claims:
        if re.search(
            r"\b(?:no|without|absence\s+of)\s+(?:[a-z-]+\s+){0,2}$",
            source[max(0, claim.start() - 40) : claim.start()],
            re.I,
        ):
            continue
        tail = re.split(r"[.!?](?:\s|$)", source[claim.end() :], maxsplit=1)[0]
        labels = re.findall(r"(?<![A-Za-z0-9])([0-9]+[a-z]?)\s*\(", tail)
        scopes = [target]
        if labels:
            # The first measured compound identifies this claim. Include the
            # following comparison sentence when a translator splits it there.
            label = rf"(?<![A-Za-z0-9]){re.escape(labels[0])}(?![A-Za-z0-9])"
            scopes = []
            for index, sentence in enumerate(sentences):
                if re.search(label, sentence):
                    scope = sentence
                    if len(labels) > 1 and index + 1 < len(sentences):
                        other = (
                            rf"(?<![A-Za-z0-9]){re.escape(labels[1])}(?![A-Za-z0-9])"
                        )
                        if re.search(other, sentences[index + 1]):
                            scope += "。" + sentences[index + 1]
                    scopes.append(scope)
        if not any(result.search(scope) for scope in scopes):
            return True
    return False


def has_omitted_scientific_content(source: str, target: str) -> bool:
    """Reject clear loss of a scientific object, without prescribing a sentence.

    These few unambiguous concepts accept standard paraphrases and traditional
    Chinese. They are evidence that the model has dropped content even when all
    formula placeholders survived. New ellipses cannot stand in for an object
    supplied by the PDF's following displayed expression.
    """
    source = unicodedata.normalize("NFKC", source)
    target = unicodedata.normalize("NFKC", target)
    # A following display supplies the condition on the iterate. Putting
    # the variable after 满足 as its object reverses that role.
    if re.fullmatch(
        r"\s*(?:an?\s+)?iterate\s+\{v\d+\}\s+satisfying\s*", source, re.I
    ) and re.search(
        r"(?:满足|滿足)\s*\{v\d+\}\s*的\s*$|"
        r"^\s*迭代\s*(?:满足|滿足).{0,8}的\s*\{v\d+\}",
        target,
    ):
        return True
    if _has_reversed_half_life_exception(
        source, target
    ) or _has_invented_dioxane_addition(source, target):
        return True
    source = _strip_non_prose(source)
    target = _strip_non_prose(target)
    if _has_premature_sequence_result(source, target):
        return True
    if _has_omitted_permeability_improvement(source, target):
        return True
    washed = re.search(
        r"\bwashed\s+(?:(?:sequentially|successively|further|repeatedly|thoroughly)\s+)?"
        r"with\s+(?:[^.;!?]{0,80}\b)?"
        r"(?:water|brine|aqueous|aq\.|saturated|sat\.|buffer|saline|"
        r"methanol|ethanol|ether|acetate|hexane|dichloromethane|acetonitrile|"
        r"hydrochloric\s+acid|sodium\s+(?:hydroxide|bicarbonate|carbonate)|"
        r"HCl|NaOH|NaHCO|NH4Cl)(?![A-Za-z])",
        source,
        re.I,
    )
    if washed and re.search(r"洗|[冲沖][净淨淋刷]", target) is None:
        # An aqueous abbreviation used to split the action from its reagent,
        # admitting a dangling translation such as "then with saturated ...".
        # Require a laboratory liquid; physical "washed out" is not this verb.
        return True
    zero_effect = re.search(
        r"\b(?:null|zero|no)(?:\s+net)?\s+effects?\b|"
        r"\bnet\s+effects?\s+(?:is|are|was|were|becomes?|remains?)\s+(?:zero|null)\b",
        source,
        re.I,
    )
    if zero_effect:
        # Check affirmative zero-effect statements only. A negated statement
        # can legitimately be paraphrased as a positive, nonzero effect.
        prefix = re.split(r"[.;:!?]", source[: zero_effect.start()])[-1]
        negated = re.search(
            r"\b(?:not|never|cannot|can't|doesn't|don't|isn't|aren't)\b", prefix, re.I
        )
        zero_result = re.search(
            r"(?:无|無|没有|沒有)(?:任何|净|淨)?(?:效应|效應|影响|影響|作用|效果)|"
            r"(?:零|0)(?:净|淨)?(?:效应|效應|影响|影響|作用|效果)|"
            r"不(?:会|會)?影[响響]|"
            r"(?:不|未)(?:会|會|再)?(?:产生|產生|造成|起|发挥|發揮)(?:任何|净|淨)?"
            r"(?:效应|效應|影响|影響|作用|效果)|"
            r"(?:效应|效應|影响|影響|作用|效果)(?:为|為|等于|等於|是|变为|變為|变成|歸|归)?"
            r"(?:零|0)(?![\d.])|"
            r"(?:效应|效應|影响|影響|作用|效果)(?:完全)?消失|"
            r"(?<!不)(?<!未)(?<!不能)(?<!无法)(?<!無法)(?<!没有)(?<!沒有)(?:抵消|抵銷|相消)",
            re.sub(r"\s+", "", target),
        )
        if not negated and zero_result is None:
            return True
    if re.search(r"…|⋯|\.{3}", target) and not re.search(
        r"…|⋯|\.{3}|\.[ \t]+\.[ \t]+\.", source
    ):
        return True
    # A displayed function follows this source fragment. Ending the Chinese
    # lead-in with "次梯度的" would instead make that function modify the
    # subgradient, reversing the grammatical relation across the display.
    if re.search(
        r"\bcomputing\s+the\s+subgradient\s+of\s*$", source, re.I
    ) and re.search(r"(?:(?:次|子|亚|亞)梯度|次导数|次導數)的\s*[：:]?\s*$", target):
        return True
    if re.search(
        r"\bi\.\s*i\.\s*d\.\s+Gaussian\s+random\s+variables\b", source, re.I
    ) and re.search(
        r"(?:独立同分布|獨立同分布)(?:的)?\s*\(\s*i\.\s*i\.\s*d\.\s*\)\s*(?:的)?\s*[。.!！]\s*"
        r"(?:(?!它们|它們|这些|這些|它是|其为|其為|是|为|為)[^。.!！?？;；]){0,60}?"
        r"高斯(?:随机变量|隨機變量)\s*(?:\([^()]{0,80}\))?\s*[。.!！]",
        target,
        re.I,
    ):
        return True
    # In a benefits statement, an active Chinese verb can express the
    # same relationship as "benefits can be derived from". Leave other
    # derivations in the paragraph subject to the normal verb check.
    if re.search(
        r"(?:带来|产生|提供|具有|帶來|帶給).{0,9}(?:益处|裨益|好处|效益|收益|益處|好處)",
        target,
    ):
        source = re.sub(
            r"\bbenefits?\s+can\s+be\s+(?:obtained|derived)\s+from\b",
            " ",
            source,
            count=1,
            flags=re.I,
        )
    concepts = (
        (
            r"\bcan\s+be\s+(?:extracted|obtained|derived)\s+from\b",
            r"提取|抽取|获取|獲取|得到|得出|获得|獲得|导出|導出|推导|推導|推得|派生|求得|求出|确定|確定|推算|计算|計算|反推",
        ),
        (r"\bdenominator\b", r"分母|除数|除數"),
        (
            r"\bsecond\s+excited\s+state\b",
            r"二激发|二激發|第二.*?激发|第二.*?激發|激发态\s*2|激發態\s*2",
        ),
        (
            r"\breference\s+experiment\b",
            r"(?=[\s\S]*(?:参考|參考|参照|參照|对照|對照|基准|基準))(?=[\s\S]*(?:实验|實驗|测试|測試))",
        ),
        (
            r"\bbench[- ]?mark(?:ing|ed)\b",
            r"基准|基準|标杆|標杆|对标|對標|评测|評測|测评|測評|性能|参照|參照",
        ),
    )
    return any(
        re.search(english, source, re.I) and re.search(chinese, target) is None
        for english, chinese in concepts
    )


def has_changed_section_identifier(source: str, target: str) -> bool:
    """Keep a numbered section's full identifier together in translated prose."""
    source = _mask_cross_reference_opaque_text(source)
    for match in re.finditer(r"\b(?:sub)?sections?\s+(\d+(?:\.\d+)+)\b", source, re.I):
        identifier = re.escape(match.group(1))
        if re.search(rf"(?<![\d.]){identifier}(?![\d.]|[A-Za-z])", target) is None:
            return True
    # A cross-column continuation can translate "Sec. I in Ref. [42]" as
    # "第 I（见文献[42]）", losing the section noun and opening another bracket.
    # Reject this precise truncation without requiring one spelling/position
    # for otherwise valid localized section references.
    for match in re.finditer(
        r"\b(?:Sec\.|Section)\s+([IVXLCDM]+|\d+(?:\.\d+)*)\b", source
    ):
        if re.search(rf"第\s*{re.escape(match.group(1))}\s*[（(]", target) or re.search(
            rf"第\s*(?:参考)?文献\s*[\[［]\d+[\]］]\s*第\s*{re.escape(match.group(1))}\s*[节章]",
            target,
        ):
            return True
    return False


_MODEL_IDENTIFIER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+:/-]*")
_LEADING_REFERENCE_NAME_RE = re.compile(
    r"^\s*(?P<name>[^:：\r\n]{1,80}?)\s*[:：]\s*(?P<description>.+)$",
    re.DOTALL,
)
_SOFTWARE_PRODUCT_SUFFIXES = (
    "kit",
    "lab",
    "studio",
    "ware",
    "works",
)
_SOURCE_CROSS_REFERENCE_IDENTIFIER = (
    r"\{\{v\d+\}\}|\{v\d+\}|"
    # Supplement chapters can repeat a dotted number on either side of
    # an uppercase component. Never accept only the leading chapter number.
    r"\d{1,3}\.(?-i:[A-Z]{1,4})\.\d+(?:\.\d+)*|"
    r"(?:[A-Za-z]\.)?[A-Za-z]?\d+(?:\.\d+)*"
    # PDF extraction can separate a panel letter from its figure number.
    # Require punctuation/end after a spaced bare letter, so the article in
    # "Figure 4 a useful example" is not swallowed as a panel suffix.
    r"(?:[A-Za-z]|\s*[（(]\s*[A-Za-z]\s*[）)]|"
    r"\s+[A-Za-z](?=\s*(?:[,;:.）)\]–—-]|$)))?|"
    r"(?-i:[IVXLCDM]+)"
)
_PANEL_IDENTIFIER_RE = re.compile(
    r"(?P<number>(?:[A-Za-z]\.)?[A-Za-z]?\d+(?:\.\d+)*)"
    r"\s*(?:[（(]\s*(?P<wrapped>[A-Za-z])\s*[）)]|(?P<bare>[A-Za-z]))$"
)
_SOURCE_CROSS_REFERENCE_RE = re.compile(
    r"\b(?P<label>figures?|figs?\.?|tables?|tbls?\.?|"
    r"equations?|eqs?\.?|references?|refs?\.?)(?![A-Za-z])"
    r"\s*(?:[（(［\[]\s*)?"
    rf"(?P<identifier>{_SOURCE_CROSS_REFERENCE_IDENTIFIER})(?![A-Za-z0-9])"
    r"(?:\s*[）)］\]])?",
    re.IGNORECASE,
)
_SOURCE_REFERENCE_LIST_SEPARATOR_RE = re.compile(
    r"\s*(?P<separator>,\s*(?:(?:and|or)\b\s*)?|" r"(?:and|or|to)\b\s*|[&–—-]\s*)",
    re.IGNORECASE,
)
_SOURCE_REFERENCE_LIST_ITEM_RE = re.compile(
    rf"(?P<open>[（(［\[])?\s*(?P<identifier>{_SOURCE_CROSS_REFERENCE_IDENTIFIER})"
    r"(?![A-Za-z0-9]|\.(?=[A-Za-z0-9]))\s*(?P<close>[）)］\]])?",
    re.IGNORECASE,
)
_CROSS_REFERENCE_TERMINAL_RE = re.compile(r"^[\s\u00a0]*[。．.!?！？]")
_TARGET_CROSS_REFERENCE_LABELS = {
    "figure": r"图",
    "table": r"表",
    "equation": r"(?:方程|公式|(?<![模方形公算等样])式)",
    "reference": r"(?:参考文献|文献)",
}
_TARGET_CROSS_REFERENCE_CANONICAL_LABELS = {
    "figure": "图",
    "table": "表",
    "equation": "式",
    "reference": "参考文献",
}
_TARGET_CROSS_REFERENCE_SAFE_TAILS = {
    "figure": r"(?:所示|的结果)?",
    "table": r"(?:所示|中)?",
    "equation": r"(?:所示|中|可见)?",
    "reference": r"(?:中报道|中所述|所述)?",
}
_SOURCE_CROSS_REFERENCE_LABELS = {
    "figure": r"fig(?:ure)?s?",
    "table": r"(?:tables?|tbls?)",
    "equation": r"eq(?:uation)?s?",
    "reference": r"(?:refs?|references?)",
}
_SCIENTIFIC_UNIT_SYMBOLS = frozenset(
    {
        "a",
        "cm",
        "ev",
        "fs",
        "gev",
        "ghz",
        "hz",
        "j",
        "k",
        "kev",
        "khz",
        "kj",
        "m",
        "ma",
        "mev",
        "mhz",
        "mk",
        "mm",
        "ms",
        "mv",
        "mw",
        "nm",
        "ns",
        "pa",
        "pm",
        "ps",
        "s",
        "thz",
        "ua",
        "um",
        "us",
        "uv",
        "uw",
        "v",
        "w",
    }
)

# Model translations occasionally duplicate a Chinese structural word at the
# same grammatical slot (for example ``式式 (5)`` for ``Eq. (5)`` or
# ``系统的的响应``).  These patterns intentionally cover only cases where
# deleting one copy is safe.  In particular, ``式式`` is corrected only when it
# is immediately followed by a parenthesized equation label; ordinary phrases
# such as ``显式式子`` are left alone.  The two lexical/grammatical sequences
# ``目的的确`` and ``标的的价值`` are likewise protected from the
# duplicate-particle rule.
_DUPLICATE_EQUATION_DESIGNATOR_RE = re.compile(
    r"式[ \t\u00a0]*式"
    r"(?=[ \t\u00a0]*[（(][ \t\u00a0]*"
    r"(?:[A-Za-z]?\d+(?:[A-Za-z]|[.\-–]\d+)?|[IVXLCDMivxlcdm]+)"
    r"[ \t\u00a0]*[）)])"
)
_DUPLICATE_ATTRIBUTE_PARTICLE_RE = re.compile(
    r"(?<![目标])的[ \t\u00a0]*的(?![ \t\u00a0]*确)"
)
_DUPLICATE_EQUATION_CUE_RE = re.compile(
    r"(?P<cue>在|由|根据|依据|利用|通过|参见)式"
    r"[ \t\u00a0]*(?:在|由|根据|依据|利用|通过|参见)式"
    r"(?=[ \t\u00a0]*[（(])"
)

# These are deliberately limited to unambiguous English grammatical glue.  The
# broader residue checks below need several words to avoid flagging preserved
# terminology, but a single untranslated predicate can still corrupt an
# otherwise Chinese scientific sentence (for example ``{v0} denotes 空间位置``).
_EMBEDDED_ENGLISH_GRAMMAR_GLUE = frozenset(
    {
        "are",
        "be",
        "been",
        "being",
        "called",
        "denote",
        "denoted",
        "denotes",
        "correspond",
        "corresponded",
        "corresponds",
        "is",
        "on",
        "represent",
        "represented",
        "represents",
        "respectively",
        "so-called",
        "was",
        "were",
        "where",
    }
)

_FUNCTION_WORDS = frozenset(
    {
        "a",
        "about",
        "after",
        "although",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "between",
        "but",
        "by",
        "can",
        "could",
        "despite",
        "did",
        "do",
        "does",
        "during",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "here",
        "hers",
        "him",
        "his",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "may",
        "might",
        "must",
        "no",
        "nor",
        "not",
        "of",
        "off",
        "on",
        "or",
        "our",
        "ours",
        "over",
        "shall",
        "she",
        "should",
        "since",
        "so",
        "some",
        "than",
        "that",
        "the",
        "their",
        "theirs",
        "them",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "under",
        "unless",
        "until",
        "up",
        "upon",
        "us",
        "via",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "whether",
        "which",
        "while",
        "who",
        "whom",
        "whose",
        "will",
        "with",
        "within",
        "without",
        "would",
        "you",
        "your",
        "yours",
    }
)


def normalize_cjk_compatibility_ideographs(text: str) -> str:
    """Normalize only characters in the two CJK compatibility blocks."""

    return "".join(
        (
            unicodedata.normalize("NFKC", char)
            if _is_cjk_compatibility_ideograph(char)
            else char
        )
        for char in text
    )


def normalize_cjk_structural_repetitions(text: str) -> str:
    """Remove only high-confidence duplicate Chinese structural words.

    This is deliberately not a general repeated-character normalizer: Chinese
    reduplication is productive, and even ``式式``/``的的`` can occur across a
    legitimate word boundary.  The closed patterns above retain those known
    contexts while repairing malformed translation output before it is cached.
    Formula placeholders and internal layout tokens contain none of the matched
    sequences and therefore remain byte-for-byte unchanged.
    """

    normalized = _DUPLICATE_EQUATION_DESIGNATOR_RE.sub("式", text)
    normalized = _DUPLICATE_EQUATION_CUE_RE.sub(
        lambda match: match.group("cue") + "式",
        normalized,
    )
    normalized = re.sub(
        r"((?:工作|研究|论文|文章|实验|分析)中\s*\[\d+(?:[,，–-]\s*\d+)*\])\s*中(?=[，,。])",
        r"\1",
        normalized,
    )
    return _DUPLICATE_ATTRIBUTE_PARTICLE_RE.sub("的", normalized)


def _chemical_reference_spans(source: str):
    """Identify reference compounds only from explicit structure/activity relations."""
    spans = []
    for match in re.finditer(
        r"\breference\s+(\d{1,3}[a-z]?)(?![A-Za-z0-9])", source, re.I
    ):
        prefix = re.split(
            r"[.!?]", source[max(0, match.start() - 400) : match.start()]
        )[-1]
        compound = re.search(
            r"\b(?:compound|drug|inhibitor)\s+\d+[a-z]?\b", prefix, re.I
        )
        relation = re.search(
            r"\b(?:analogue|analog|homologue|homolog)\s+of\s*$|"
            r"\b(?:activity|potency)\s+(?:to|with|than)\s*$",
            prefix,
            re.I,
        )
        property_comparison = re.search(
            r"\bpotency\b[^.!?]{0,100}\bphysicochemical\b[^.!?]{0,80}"
            r"\bprofile\b[^.!?]{0,80}\b(?:from|to|with)\s*$",
            prefix,
            re.I,
        )
        after = source[match.end() :]
        benchmark = re.match(
            r"\s+was\s+(?:first\s+)?bench[- ]?marked\s*\.\s*", after, re.I
        )
        prior_context = source[max(0, match.start() - 500) : match.start()]
        benchmark_compound = bool(
            benchmark
            and (
                re.match(r"This\s+compound\b", after[benchmark.end() :], re.I)
                or (
                    re.search(r"\b(?:analogues?|compounds?)\b", prior_context, re.I)
                    and re.search(
                        r"\b(?:DMPK|hepatocytes?|pharmacokinetic\w*)\b",
                        prior_context,
                        re.I,
                    )
                )
            )
        )
        if (compound and relation) or property_comparison or benchmark_compound:
            spans.append((match.start(), match.end(), match[1]))
    return spans


def normalize_scientific_cross_reference_placement(
    source: str,
    target: str,
) -> str | None:
    """Validate and narrowly repair translated Fig./Eq./Ref. number placement.

    The rule is enabled only by an explicit English cross-reference in ``source``.
    A valid Chinese result keeps the same identifier immediately after ``图``,
    ``式``/``方程``/``公式``, or ``参考文献``.  The only automatic repair moves an
    identifier across one erroneous full stop and a small closed set of Chinese
    tails such as ``所示`` or ``中报道``.  Missing labels, arbitrary intervening
    prose, URLs, mathematics, ordinary numbers, and ambiguous placements fail
    closed so the caller can retry the translation.
    """

    masked_source = _mask_cross_reference_opaque_text(source)
    # A solver identifier after the name of a differential equation is
    # explanatory text. The method and its visible pair of delimiters must
    # stay with the equation name, but it is not an equation number.
    for method in re.finditer(
        r"\bmaster\s+(?P<label>equation)\s*\(\s*(?P<token>\{v\d+\})\s*\)",
        masked_source,
        re.I,
    ):
        if (
            re.search(
                r"\b(?:solvers?|keyword argument|functions?)\b", masked_source, re.I
            )
            and source.count(method["token"]) == target.count(method["token"]) == 1
            and re.search(
                r"主方程\s*[（(]\s*" + re.escape(method["token"]) + r"\s*[）)]",
                target,
            )
        ):
            left, right = method.span("label")
            masked_source = (
                masked_source[:left] + " " * (right - left) + masked_source[right:]
            )
    # In "using the first frame as reference [n]" the frame is the
    # reference. The bracketed citation still has to survive, even when
    # Chinese puts the alignment or correction verb before the citation.
    for match in re.finditer(
        r"\b(?:using|used|taking|took|with)\s+[^.;?!\[\]\r\n]{2,110}?"
        r"\bas (?:the |a )?(?P<label>reference)\s*\[(?P<id>\d{1,4})\]",
        masked_source,
        re.I,
    ):
        number = match["id"]
        citation = rf"\[\s*{number}\s*\]"
        if len(re.findall(citation, masked_source)) == 1 and re.search(
            r"(?:为|作|作为)(?:参考|参照|基准)(?!文献)[^。！？；\[\]［］]{0,36}"
            + citation,
            unicodedata.normalize("NFKC", target),
        ):
            left, right = match.span("label")
            masked_source = (
                masked_source[:left] + " " * (right - left) + masked_source[right:]
            )
    # A year in the title of a manual can immediately follow the noun
    # "reference". It is still required in the translation, but need not
    # follow the Chinese label for a numbered bibliographic citation.
    for edition in re.finditer(
        r"\b(?:technical|programming|software|user|language) (?P<label>reference)"
        r"\s+(?P<year>(?:19|20)\d{2})\s+(?:update|release|revision|edition)\b",
        masked_source,
        re.I,
    ):
        if not re.search(r"(?<!\d)" + edition["year"] + r"(?!\d)", target):
            return None
        left, right = edition.span("label")
        masked_source = (
            masked_source[:left] + " " * (right - left) + masked_source[right:]
        )
    # In an explicit compound analogue/activity comparison, "reference 3"
    # means the reference compound, not publication number 3. Validate its
    # chemical role and number separately, then leave it out of bibliography
    # placement rules. Ordinary "as reported in reference 3" remains a citation.
    compound_label = (
        r"(?:(?:参考|參考|参照|參照|参比|參比|对照|對照)?"
        r"(?:化合物|药物|藥物|抑制剂|抑制劑)|"
        r"(?:参考|參考|参照|參照|参比|參比|对照|對照)(?:物)?)"
    )
    for start, end, number in _chemical_reference_spans(masked_source):
        if (
            re.search(rf"{compound_label}\s*{re.escape(number)}(?![A-Za-z0-9])", target)
            is None
        ):
            return None
        masked_source = (
            masked_source[:start] + " " * (end - start) + masked_source[end:]
        )
    # "equation (Y = Bottom + ... , where Y ...)" introduces the expression
    # itself, not an equation number. A split-font Y= may be one opaque token.
    # Require several formula tokens, visible algebra, and a variable-definition
    # clause; a closed "equation ({v0})" reference must still be checked.
    definition = re.compile(
        r"\b(?P<label>equation)\s*[(（]\s*(?:\{\{v\d+\}\}|\{v\d+\})"
        r"(?P<expression>[^.!?;\r\n]{1,400}?)\bwhere\b",
        re.I,
    )
    for match in definition.finditer(masked_source):
        expression = match.group("expression")
        if (
            not expression.lstrip().startswith((")", "）", "]", "］"))
            and len(_FORMULA_PLACEHOLDER_RE.findall(expression)) >= 2
            and re.search(r"[=+/*^]", expression)
        ):
            start, end = match.span("label")
            masked_source = (
                masked_source[:start] + " " * (end - start) + masked_source[end:]
            )
    normalized = target
    consumed_groups: dict[tuple, int] = {}
    for start, end, kind, identifiers, separators in _source_reference_groups(
        masked_source
    ):
        group_pattern = _target_reference_group_pattern(kind, identifiers, separators)
        matches = _balanced_cross_reference_matches(group_pattern, normalized)
        key = (kind, identifiers, separators)
        used = consumed_groups.get(key, 0)
        if len(matches) <= used:
            # A list is one reference unit.  Finding only its first number is
            # insufficient when later numbers have moved into unrelated prose.
            return None
        match = matches[used]
        group_text = normalized[match.start() : match.end()]
        group_text = re.sub(
            rf"(?i)(?<![A-Za-z])(?:{_SOURCE_CROSS_REFERENCE_LABELS[kind]})"
            r"\.?(?![A-Za-z])",
            _TARGET_CROSS_REFERENCE_CANONICAL_LABELS[kind],
            group_text,
        )
        normalized = (
            normalized[: match.start()] + group_text + normalized[match.end() :]
        )
        consumed_groups[key] = used + 1
        # Group members were validated together, including shared parentheses.
        # Do not subsequently repair the first member as an isolated reference.
        masked_source = (
            masked_source[:start] + " " * (end - start) + masked_source[end:]
        )
    references: list[tuple[str, str, bool]] = []
    for match in _SOURCE_CROSS_REFERENCE_RE.finditer(masked_source):
        identifier_end = match.end("identifier")
        while suffix := _FORMULA_PLACEHOLDER_RE.match(masked_source, identifier_end):
            # A font boundary can split a reference into a visible prefix and
            # an opaque suffix, such as ``Eqs. (7{v0}``.  The placeholder may
            # contain the rest of a range and its closing delimiter.  Keep the
            # compound identifier intact instead of balancing the visible prefix
            # as though it were a complete reference.
            identifier_end = suffix.end()
        raw_label = match.group("label").casefold()
        kind = (
            "figure"
            if raw_label.startswith("fig")
            else (
                "table"
                if raw_label.startswith(("tab", "tbl"))
                else "equation" if raw_label.startswith("eq") else "reference"
            )
        )
        following = masked_source[match.end() :]
        references.append(
            (
                kind,
                source[match.start("identifier") : identifier_end],
                _CROSS_REFERENCE_TERMINAL_RE.match(following) is not None,
            )
        )
    if not references:
        return normalized

    consumed: dict[tuple[str, str], int] = {}
    for kind, identifier, source_is_terminal in references:
        normalized = _normalize_duplicate_cross_reference_labels(
            normalized,
            kind,
            identifier,
        )
        normalized = _normalize_english_cross_reference_label(
            normalized,
            kind,
            identifier,
        )
        key = (kind, identifier.casefold())
        used = consumed.get(key, 0)
        correct = _target_cross_reference_pattern(kind, identifier)
        opaque_references = tuple(
            (k, i) for k, i, _ in references if _FORMULA_PLACEHOLDER_RE.search(i)
        )
        correct_count = len(
            _balanced_cross_reference_matches(correct, normalized, opaque_references)
        )
        if correct_count > used:
            consumed[key] = used + 1
            continue
        if _FORMULA_PLACEHOLDER_RE.search(identifier) and not (
            _FORMULA_PLACEHOLDER_RE.fullmatch(identifier)
        ):
            # The hidden suffix prevents safe delimiter or placement repairs.
            # Still require a correctly adjacent label; do not accept arbitrary
            # intervening prose simply because part of the identifier is opaque.
            return None
        repaired = _repair_one_misplaced_cross_reference(
            normalized,
            kind,
            identifier,
            source_is_terminal=source_is_terminal,
        )
        if (
            repaired is None
            or len(
                _balanced_cross_reference_matches(correct, repaired, opaque_references)
            )
            <= used
        ):
            return None
        normalized = repaired
        consumed[key] = used + 1
    normalized = _normalize_terminal_figure_example_artifact(source, normalized)
    return _normalize_simplifying_equation_phrases(source, normalized)


def _source_reference_groups(
    source: str,
) -> list[tuple[int, int, str, tuple[str, ...], tuple[str, ...]]]:
    """Read explicit citation lists without guessing from arbitrary nearby numbers."""

    groups = []
    covered_until = 0
    for first in _SOURCE_CROSS_REFERENCE_RE.finditer(source):
        if first.start() < covered_until:
            continue
        label = first.group("label").casefold().rstrip(".")
        kind = (
            "figure"
            if label.startswith("fig")
            else (
                "table"
                if label.startswith(("tab", "tbl"))
                else "equation" if label.startswith("eq") else "reference"
            )
        )
        if _FORMULA_PLACEHOLDER_RE.match(source, first.end("identifier")):
            continue
        before_identifier = source[first.start() : first.start("identifier")].rstrip()
        after_identifier = source[first.end("identifier") : first.end()].strip()
        first_open = (
            before_identifier[-1:]
            if before_identifier.endswith(("(", "（", "[", "［"))
            else ""
        )
        first_wrapped = bool(first_open) and after_identifier in (")", "）", "]", "］")
        shared_open = first_open if first_open and not first_wrapped else ""
        plural = label.endswith("s")
        identifiers = [first.group("identifier")]
        separators = []
        cursor = first.end()
        while separator := _SOURCE_REFERENCE_LIST_SEPARATOR_RE.match(source, cursor):
            item_start = separator.end()
            labelled = _SOURCE_CROSS_REFERENCE_RE.match(source, item_start)
            if labelled is not None:
                if separator.group("separator").strip() == "," and re.search(
                    r"(?:\bcompar(?:ed|ing)\s+(?:with|to)|\bunlike|\bin\s+contrast\s+to)\s*$",
                    source[max(0, first.start() - 64) : first.start()],
                    re.IGNORECASE,
                ):
                    # In ``Compared with Fig. 3(a), Figs. 3(b)-(d) ...``
                    # the comma closes a comparison clause. It is not one
                    # citation list: Chinese correctly inserts 相比 before
                    # the second reference. Both units are still validated.
                    break
                same_kind = (
                    re.fullmatch(
                        _SOURCE_CROSS_REFERENCE_LABELS[kind] + r"\.?",
                        labelled.group("label"),
                        re.IGNORECASE,
                    )
                    is not None
                )
                if not same_kind:
                    break
                item = labelled
            else:
                item = _SOURCE_REFERENCE_LIST_ITEM_RE.match(source, item_start)
                previous_panel = _PANEL_IDENTIFIER_RE.fullmatch(identifiers[-1])
                shorthand_panel = re.match(
                    r"[（(]\s*(?P<letter>[A-Za-z])\s*[）)]", source[item_start:]
                )
                if item is None and previous_panel is not None and shorthand_panel:
                    # "... as in Fig. 1(g), (b) a pulse ..." moves to the
                    # caption's next item, not a reference to panel 1(b).
                    if (
                        not plural
                        and separator["separator"].strip() == ","
                        and re.match(
                            r"\s+(?:a|an|the)\s+[A-Za-z]",
                            source[item_start + shorthand_panel.end() :],
                            re.I,
                        )
                    ):
                        break
                    # ``Figs. 4(c) and (d)`` repeats only the panel suffix.
                    # Retain the inherited number so its second panel cannot
                    # silently disappear or attach to an unrelated figure.
                    identifiers.append(
                        previous_panel.group("number")
                        + "("
                        + shorthand_panel.group("letter")
                        + ")"
                    )
                    raw_separator = separator.group("separator").strip().casefold()
                    separators.append(
                        "range"
                        if raw_separator in {"-", "–", "—", "to"}
                        else "or" if raw_separator.endswith("or") else "list"
                    )
                    cursor = item_start + shorthand_panel.end()
                    continue
                shared_close = bool(
                    item is not None
                    and shared_open
                    and not item.group("open")
                    and item.group("close")
                    and (
                        (shared_open in "(（" and item.group("close") in ")）")
                        or (shared_open in "[［" and item.group("close") in "]］")
                    )
                )
                if item is None or (
                    bool(item.group("open")) != bool(item.group("close"))
                    and not shared_close
                ):
                    break
                # Singular "Eq. 1 and 2 layers" does not prove that 2 is another
                # reference. Paired parentheses or a plural/repeated label do.
                if (
                    not plural
                    and not shared_open
                    and not (first_wrapped and item.group("open"))
                ):
                    break
            if _FORMULA_PLACEHOLDER_RE.match(source, item.end("identifier")):
                break
            raw_separator = separator.group("separator").strip().casefold()
            # "Comparing Figs. 3(a) and 3(b) to Figs. 3(c) and
            # 3(d)" compares two sets of panels. Keep both ordered
            # lists, but do not require a range between the sets.
            if (
                raw_separator == "to"
                and labelled is not None
                and re.search(
                    r"\bcompar(?:e|es|ing|ed)\s*$",
                    source[max(0, first.start() - 32) : first.start()],
                    re.I,
                )
            ):
                relation = "comparison"
            else:
                relation = (
                    "range"
                    if raw_separator in {"-", "–", "—", "to"}
                    else "or" if raw_separator.endswith("or") else "list"
                )
            identifiers.append(item.group("identifier"))
            separators.append(relation)
            cursor = item.end()
            if labelled is None and shared_close:
                break
        if len(identifiers) > 1:
            groups.append(
                (first.start(), cursor, kind, tuple(identifiers), tuple(separators))
            )
            covered_until = cursor
    return groups


def _target_reference_group_pattern(
    kind: str,
    identifiers: tuple[str, ...],
    separators: tuple[str, ...],
) -> re.Pattern[str]:
    label = (
        rf"(?:{_TARGET_CROSS_REFERENCE_LABELS[kind]}|"
        rf"(?i:(?<![A-Za-z]){_SOURCE_CROSS_REFERENCE_LABELS[kind]}\.?(?![A-Za-z])))"
    )
    joins = {
        "list": r"(?:[,，、]\s*(?:(?:以及|和|及|与|(?i:and))\s*)?|以及|和|及|与|&|(?i:and))",
        "or": r"(?:[,，、]\s*)?(?:或者|或|(?i:or))",
        "range": r"(?:[-–—~～]|至|到|(?i:to))",
        "comparison": r"(?:与|和|同|跟|及|、|(?i:to|with))",
    }
    bare = [
        _reference_identifier_body_pattern(identifier)
        + r"(?![A-Za-z0-9]|\.(?=[A-Za-z0-9]))"
        for identifier in identifiers
    ]
    wrapped = [
        rf"(?:[（(]\s*{item}\s*[）)]|[［\[]\s*{item}\s*[］\]]|" rf"{item})"
        for item in bare
    ]
    for index in range(1, len(identifiers)):
        previous_panel = _PANEL_IDENTIFIER_RE.fullmatch(identifiers[index - 1])
        panel = _PANEL_IDENTIFIER_RE.fullmatch(identifiers[index])
        if (
            panel is not None
            and previous_panel is not None
            and panel.group("number") == previous_panel.group("number")
        ):
            letter = re.escape(panel.group("wrapped") or panel.group("bare"))
            wrapped[index] = rf"(?:{wrapped[index]}|[（(]\s*{letter}\s*[）)])"

    def joined(items: list[str]) -> str:
        result = items[0]
        for relation, item in zip(separators, items[1:], strict=True):
            result += rf"\s*{joins[relation]}\s*(?:{label}\s*)?{item}"
        return result

    return re.compile(
        rf"{label}\s*(?:{joined(wrapped)}|[（(]\s*{joined(bare)}\s*[）)]|"
        rf"[［\[]\s*{joined(bare)}\s*[］\]])"
    )


def _mask_cross_reference_opaque_text(text: str) -> str:
    """Mask non-prose while retaining offsets and formula placeholders."""

    masked = text
    for pattern in (
        _FENCED_CODE_RE,
        _INLINE_CODE_RE,
        _DISPLAY_DOLLAR_MATH_RE,
        _INLINE_DOLLAR_MATH_RE,
        _PAREN_MATH_RE,
        _BRACKET_MATH_RE,
        _EMAIL_RE,
        _URL_RE,
        _DOI_RE,
    ):
        masked = pattern.sub(lambda match: " " * len(match.group(0)), masked)
    return masked


def _reference_identifier_body_pattern(identifier: str) -> str:
    """Treat a panel suffix as part of its figure/equation identifier."""

    panel = _PANEL_IDENTIFIER_RE.fullmatch(identifier)
    if panel is None:
        return re.escape(identifier)
    number = re.escape(panel.group("number"))
    letter = re.escape(panel.group("wrapped") or panel.group("bare"))
    return rf"{number}\s*(?:[（(]\s*{letter}\s*[）)]|{letter})"


def _target_identifier_pattern(
    identifier: str, *, enclosed_reference: bool = False
) -> str:
    escaped = _reference_identifier_body_pattern(identifier)
    if _FORMULA_PLACEHOLDER_RE.fullmatch(identifier):
        return escaped
    if _FORMULA_PLACEHOLDER_RE.search(identifier):
        # A compound identifier may end with an opaque closing delimiter.  Only
        # match its exact visible prefix and tokens, allowing an opening delimiter
        # before them without manufacturing a closing one inside the atom.
        return rf"(?:[（(]\s*)?{escaped}"
    # Parentheses are optional, but they must be balanced when present.  The
    # former pair of independent optionals accepted malformed output such as
    # ``式(8中`` and allowed it into the cache as a valid cross-reference.
    # A bare identifier can end immediately before an outer prose delimiter,
    # e.g. ``（见图1(a)）``. Check that outer wrapper with its actual context in
    # _balanced_cross_reference_matches instead of rejecting it here and then
    # misrepairing a valid reference by inserting another opening parenthesis.
    bare_end = ""
    return (
        rf"(?<![A-Za-z0-9.])(?:"
        rf"[（(]\s*{escaped}\s*[）)]|[［\[]\s*{escaped}\s*[］\]]|"
        rf"{escaped}{bare_end}"
        # A sentence/caption-final ASCII full stop is punctuation, not part of
        # the identifier.  Still reject decimal/version continuations such as
        # ``1.2`` so a shorter identifier cannot match their prefix.
        rf")(?![A-Za-z0-9]|\.(?=[A-Za-z0-9]))"
    )


def _labelled_reference_pattern(label: str, body: str, enclosed_body: str) -> str:
    """Distinguish brackets around an identifier from a whole reference.

    In ``[Fig. 1(d)]`` the last bracket belongs to the outer reference, not to
    the panel identifier. Relax its trailing-close check only inside a matched
    outer pair, retaining rejection of stray or missing identifier brackets.
    """
    alternatives = [rf"{label}[\s\u00a0]*{body}"]
    for opening, closing in (("[", "]"), ("［", "］"), ("(", ")"), ("（", "）")):
        alternatives.append(
            rf"{re.escape(opening)}\s*{label}[\s\u00a0]*"
            rf"{enclosed_body}\s*{re.escape(closing)}"
        )
    return "(?:" + "|".join(alternatives) + ")"


def _target_cross_reference_pattern(kind: str, identifier: str) -> re.Pattern[str]:
    return re.compile(
        _labelled_reference_pattern(
            rf"(?:{_TARGET_CROSS_REFERENCE_LABELS[kind]})",
            _target_identifier_pattern(identifier),
            _target_identifier_pattern(identifier, enclosed_reference=True),
        )
    )


def _balanced_cross_reference_matches(
    pattern: re.Pattern[str], target: str, opaque_references=()
) -> tuple[re.Match[str], ...]:
    """Check only outer delimiters immediately surrounding a reference.

    A regex can otherwise match the valid inner fragment of ``[图1(d)`` or
    ``[图1(d)]]``. Allow prose inside a balanced wrapper, as in ``(图1中所示)``,
    while keeping missing identifier-parenthesis repairs independent.
    """
    masked = _mask_cross_reference_opaque_text(target)
    pairs = {"(": ")", "（": "）", "[": "]", "［": "］"}
    closing = set(pairs.values())
    opaque_openers = set()
    for kind, identifier in opaque_references:
        for opaque in _target_cross_reference_pattern(kind, identifier).finditer(
            masked
        ):
            # A source-proven split identifier may hide its closing delimiter
            # in the formula glyphs. It must not enclose a later reference.
            token = _FORMULA_PLACEHOLDER_RE.search(opaque.group())
            prefix = opaque.group()[: token.start()] if token else ""
            if prefix.count("(") + prefix.count("（") > prefix.count(
                ")"
            ) + prefix.count("）"):
                opaque_openers.update(
                    opaque.start() + offset
                    for offset, char in enumerate(prefix)
                    if char in "(（"
                )
    accepted = []
    for match in pattern.finditer(masked):
        prefix_stack = []
        for offset, char in enumerate(masked[: match.start()]):
            if char in pairs and offset not in opaque_openers:
                prefix_stack.append((offset, pairs[char]))
            elif char in closing:
                if prefix_stack and prefix_stack[-1][1] == char:
                    prefix_stack.pop()
                else:
                    prefix_stack.clear()
        start = prefix_stack[0][0] if prefix_stack else match.start()
        if start == match.start() and masked[start] not in pairs:
            following = masked[match.end() :].lstrip()
            if not following or following[0] not in closing:
                accepted.append(match)
            continue
        stack = []
        cursor = start
        valid = True
        while cursor < len(masked):
            char = masked[cursor]
            if cursor >= match.end() and not stack and not char.isspace():
                if char in closing:
                    valid = False
                break
            if char in pairs:
                stack.append(pairs[char])
            elif char in closing:
                if not stack or stack.pop() != char:
                    valid = False
                    break
            cursor += 1
        # A protected formula may itself contain a closing delimiter. Without
        # its glyph context, an outer wrapper's apparent imbalance is unknown;
        # do not reject or rewrite an otherwise valid reference inside it.
        if (valid and not stack) or _FORMULA_PLACEHOLDER_RE.search(
            masked[start:cursor]
        ):
            accepted.append(match)
    return tuple(accepted)


def _normalize_duplicate_cross_reference_labels(
    target: str,
    kind: str,
    identifier: str,
) -> str:
    """Collapse one bilingual or duplicated label for an explicit source ref."""

    target_label = _TARGET_CROSS_REFERENCE_LABELS[kind]
    identifier_pattern = _target_identifier_pattern(identifier)
    bilingual = re.compile(
        rf"(?i)(?<![A-Za-z])(?:{_SOURCE_CROSS_REFERENCE_LABELS[kind]})"
        rf"\.?(?![A-Za-z])\s*(?=(?:{target_label})\s*{identifier_pattern})"
    )
    normalized = bilingual.sub("", target, count=1)
    duplicated = re.compile(
        rf"(?P<label>{target_label})\s*(?:{target_label})"
        rf"(?=\s*{identifier_pattern})"
    )
    return duplicated.sub(lambda match: match.group("label"), normalized, count=1)


def _normalize_english_cross_reference_label(
    target: str,
    kind: str,
    identifier: str,
) -> str:
    """Translate an otherwise correctly placed English reference label locally.

    A complete Chinese sentence that preserves ``Eq. (2.5)`` or ``Figure C.1``
    is safe and useful; rejecting it caused the caller to discard the whole
    translation and restore the English source paragraph.  The source document
    already proves the reference kind and identifier, so replacing only that
    adjacent label is deterministic.
    """

    source_label = _SOURCE_CROSS_REFERENCE_LABELS[kind]
    label_pattern = rf"(?<![A-Za-z])(?:{source_label})\.?(?![A-Za-z])"
    pattern = re.compile(
        _labelled_reference_pattern(
            label_pattern,
            _target_identifier_pattern(identifier),
            _target_identifier_pattern(identifier, enclosed_reference=True),
        ),
        re.IGNORECASE,
    )
    canonical = _TARGET_CROSS_REFERENCE_CANONICAL_LABELS[kind]
    return pattern.sub(
        lambda match: re.sub(
            label_pattern, canonical, match.group(0), count=1, flags=re.IGNORECASE
        ),
        target,
    )


def _repair_one_misplaced_cross_reference(
    target: str,
    kind: str,
    identifier: str,
    *,
    source_is_terminal: bool,
) -> str | None:
    label_pattern = _TARGET_CROSS_REFERENCE_LABELS[kind]
    tail_pattern = _TARGET_CROSS_REFERENCE_SAFE_TAILS[kind]
    panel = _PANEL_IDENTIFIER_RE.fullmatch(identifier)
    if panel is not None:
        # A panel is not an independent prose parenthesis.  In results such as
        # ``图4所示(b)`` the old number-only check silently accepted a detached
        # suffix.  Move it across only an unambiguous locative/display tail;
        # arbitrary intervening prose must be retried instead of rearranged.
        number = re.escape(panel.group("number"))
        letter = re.escape(panel.group("wrapped") or panel.group("bare"))
        detached_panel = re.compile(
            rf"(?P<label>{label_pattern})(?P<space>[\s\u00a0]*)"
            rf"(?P<number>{number})(?![A-Za-z0-9.])"
            rf"(?P<tail>中所示|所示|中)\s*"
            rf"(?P<panel>[（(]\s*{letter}\s*[）)])"
        )
        matches = tuple(
            detached_panel.finditer(_mask_cross_reference_opaque_text(target))
        )
        if len(matches) == 1:
            match = matches[0]
            return (
                target[: match.start()]
                + match.group("label")
                + match.group("space")
                + match.group("number")
                + match.group("panel")
                + match.group("tail")
                + target[match.end() :]
            )
    if not _FORMULA_PLACEHOLDER_RE.fullmatch(identifier):
        escaped_identifier = re.escape(identifier)
        # If the source supplies the exact scientific reference, balancing one
        # adjacent delimiter is deterministic.  This avoids accepting
        # ``式(8中`` or repeatedly regenerating a formula-dense paragraph.
        missing_close = re.compile(
            rf"(?P<label>{label_pattern})(?P<space>[\s\u00a0]*)"
            rf"(?P<open>[（(])(?P<inner>[\s\u00a0]*)"
            rf"(?P<identifier>{escaped_identifier})(?P<after>[\s\u00a0]*)"
            rf"(?![）)A-Za-z0-9.])"
        )
        missing_close_matches = tuple(
            missing_close.finditer(_mask_cross_reference_opaque_text(target))
        )
        if len(missing_close_matches) == 1:
            match = missing_close_matches[0]
            closing = "）" if match.group("open") == "（" else ")"
            # Some translations move the closing delimiter to the end of a
            # short Chinese clause: ``式(8中所得结果的推广).``.  Relocate that
            # delimiter instead of inserting a second one.
            displaced_close = re.match(
                r"(?P<body>[^()（）\r\n。！？；;]{1,96})"
                r"(?P<close>[）)])(?=[\s\u00a0]*[。．.!！?？,，;；])",
                target[match.end() :],
            )
            if (
                displaced_close is not None
                and displaced_close.group("close") == closing
            ):
                return (
                    target[: match.end()]
                    + closing
                    + displaced_close.group("body")
                    + target[match.end() + displaced_close.end() :]
                )
            return target[: match.end()] + closing + target[match.end() :]

        missing_open = re.compile(
            rf"(?P<label>{label_pattern})(?P<space>[\s\u00a0]*)"
            rf"(?P<identifier>{escaped_identifier})(?P<inner>[\s\u00a0]*)"
            rf"(?P<close>[）)])"
        )
        missing_open_matches = tuple(
            missing_open.finditer(_mask_cross_reference_opaque_text(target))
        )
        if len(missing_open_matches) == 1:
            match = missing_open_matches[0]
            opening = "（" if match.group("close") == "）" else "("
            return (
                target[: match.start("identifier")]
                + opening
                + target[match.start("identifier") :]
            )

    misplaced = re.compile(
        rf"(?P<label>{label_pattern})(?P<tail>{tail_pattern})"
        rf"[\s\u00a0]*[。．.]\s*"
        rf"(?P<identifier>{_target_identifier_pattern(identifier)})"
    )
    matches = tuple(misplaced.finditer(_mask_cross_reference_opaque_text(target)))
    if len(matches) == 1:
        match = matches[0]
        following = target[match.end() :]
        following_has_terminal = (
            _CROSS_REFERENCE_TERMINAL_RE.match(following) is not None
        )
        terminal = "。" if source_is_terminal and not following_has_terminal else ""
        replacement = (
            target[match.start("label") : match.end("label")]
            + target[match.start("identifier") : match.end("identifier")]
            + target[match.start("tail") : match.end("tail")]
            + terminal
        )
        return target[: match.start()] + replacement + target[match.end() :]

    if kind != "equation":
        return None
    # A common Chinese MT failure translates ``in Eq. (6)`` as ``在式中……。
    # (6)``.  Moving the identifier back is safe only within one short clause,
    # with an explicit equation label and the same source identifier.
    delayed = re.compile(
        rf"(?P<prefix>在?)(?P<label>{label_pattern})(?P<tail>中)"
        rf"(?P<body>[^。！？；;\r\n]{{1,96}})"
        rf"[\s\u00a0]*[。．.]\s*"
        rf"(?P<identifier>{_target_identifier_pattern(identifier)})"
    )
    delayed_matches = tuple(delayed.finditer(_mask_cross_reference_opaque_text(target)))
    if len(delayed_matches) != 1:
        return None
    match = delayed_matches[0]
    replacement = (
        target[match.start("prefix") : match.end("prefix")]
        + target[match.start("label") : match.end("label")]
        + target[match.start("identifier") : match.end("identifier")]
        + target[match.start("tail") : match.end("tail")]
        + target[match.start("body") : match.end("body")]
    )
    return target[: match.start()] + replacement + target[match.end() :]


def _normalize_simplifying_equation_phrases(source: str, target: str) -> str:
    """Repair a narrow MT calque of ``Simplifying Eq. (N)`` in Chinese."""

    masked_source = _mask_cross_reference_opaque_text(source)
    identifiers = tuple(
        match.group("identifier")
        for match in re.finditer(
            r"\bsimplif(?:y|ies|ied|ying)\s+"
            r"(?:eq(?:uation)?)\.?(?:\s*[（(])?\s*"
            r"(?P<identifier>\{\{v\d+\}\}|\{v\d+\}|"
            r"[A-Za-z]?\d+(?:\.\d+)?[A-Za-z]?)",
            masked_source,
            re.IGNORECASE,
        )
    )
    normalized = target
    for identifier in identifiers:
        identifier_pattern = _target_identifier_pattern(identifier)
        calque = re.compile(
            rf"化简(?:方程|公式)\s*(?:[。；;，,]\s*)?"
            rf"(?:通过|利用|由)\s*"
            rf"(?:方程|公式|(?<![模方形公算等样])式)\s*"
            rf"(?P<identifier>{identifier_pattern})"
        )
        matches = tuple(calque.finditer(normalized))
        if len(matches) != 1:
            continue
        match = matches[0]
        normalized = (
            normalized[: match.start()]
            + "化简式"
            + normalized[match.start("identifier") : match.end("identifier")]
            + normalized[match.end() :]
        )
    return normalized


def _normalize_terminal_figure_example_artifact(source: str, target: str) -> str:
    """Drop a stray ``中。`` before a translated ``For example`` sentence.

    Some MT results render ``see Fig. 3c. For example, ...`` as
    ``见图3c。中。例如，...``.  Removing that otherwise malformed locative is
    safe only when the source itself proves that the figure reference ends the
    sentence and that the next sentence begins with ``For example``.  Correct
    ``图中`` prose, non-terminal references, and arbitrary target-only occurrences
    therefore remain untouched.
    """

    masked_source = _mask_cross_reference_opaque_text(source)
    identifiers = tuple(
        match.group("identifier")
        for match in re.finditer(
            r"\b(?:see|cf\.)?\s*"
            r"fig(?:ure)?\.?\s*(?:[（(]\s*)?"
            r"(?P<identifier>\{\{v\d+\}\}|\{v\d+\}|"
            r"[A-Za-z]?\d+(?:\.\d+)?[A-Za-z]?)"
            r"(?:\s*[）)])?\s*[.!?]\s*"
            r"for\s+example\b",
            masked_source,
            re.IGNORECASE,
        )
    )
    normalized = target
    for identifier in identifiers:
        reference = _target_cross_reference_pattern("figure", identifier).pattern
        artifact = re.compile(
            rf"(?P<reference>{reference})"
            r"(?P<terminal>[。．.!?])\s*"
            r"中\s*[。．.]\s*(?P<example>例如)"
        )
        matches = tuple(
            artifact.finditer(_mask_cross_reference_opaque_text(normalized))
        )
        if len(matches) != 1:
            continue
        match = matches[0]
        normalized = (
            normalized[: match.start()]
            + normalized[match.start("reference") : match.end("reference")]
            + normalized[match.start("terminal") : match.end("terminal")]
            + normalized[match.start("example") : match.end("example")]
            + normalized[match.end() :]
        )
    return normalized


def _is_cjk_compatibility_ideograph(char: str) -> bool:
    codepoint = ord(char)
    return 0xF900 <= codepoint <= 0xFAFF or 0x2F800 <= codepoint <= 0x2FA1F


_NAMED_ORGANIZATION = re.compile(
    r"\b(?:"
    r"(?:IEEE|ACM)\s+(?:Transactions\s+on|TRANSACTIONS\s+ON|Journal\s+of|JOURNAL\s+OF)"
    r"|[A-Z][A-Za-z'-]+\s+(?:Centre|Center|Institute)\s+for"
    r")(?:\s+(?:[A-Z][A-Za-z'-]*,?|of|and|the|for|in|on)){2,12}"
    r"(?=\s*[(（](?P<acronym>[A-Z][A-Z0-9-]{1,15})\b)"
)
_INITIALS = re.compile(r"(?<![A-Za-z])[A-ZÀ-Þ]\.(?:-?[A-ZÀ-Þ]{1,3}\.){1,3}")
_ACKNOWLEDGED_PERSON = re.compile(
    r"(?<![A-Za-z])(?:[A-ZÀ-Þ]\.\s*-?\s*){1,4}"
    r"(?:(?:de|del|van|von|der)\s+){0,3}"
    r"[A-ZÀ-Þ](?:[a-zA-ZÀ-ÖØ-öø-ÿ'’\-]|\{v\d+\}){1,50}"
)
_FUNDER_NAME = re.compile(
    r"\b(?:[A-Z][A-Za-z'-]*\s+)(?:(?:[A-Z][A-Za-z'-]*|and|of|for)\s+){1,9}"
    r"(?:Foundation|Society|Center|Centre|Initiative|Fellowship|Institute)\b"
)


def _mask_named_organizations(source: str, target: str) -> tuple[str, str]:
    """Ignore a source-anchored official name with its acronym in running prose."""
    if not re.search(r"[\u3400-\u9fff]", target):
        return source, target
    # A long list of contributors' initials is often interleaved with the
    # description of their work. Check the work even when all initials match.
    initials = _INITIALS.findall(source)
    if len(initials) >= 3 and initials == _INITIALS.findall(target):
        source, target = _INITIALS.sub(" ", source), _INITIALS.sub(" ", target)
    if re.search(r"\b(?:acknowledg\w*|support(?:ed)?|funded|thank)\b", source, re.I):
        for m in reversed(list(_FUNDER_NAME.finditer(source))):
            name = re.sub(r"\s+", " ", m[0])
            if name in target:
                source = source[: m.start()] + " " + source[m.end() :]
                target = target.replace(name, " ", 1)
    for match in reversed(list(_NAMED_ORGANIZATION.finditer(source))):
        name = match[0]
        if not source[: match.start()].strip():
            continue
        acronym = match["acronym"]
        pattern = re.compile(
            re.escape(name) + rf"(?=\s*[(（]{re.escape(acronym)}\b)", re.I
        )
        if pattern.search(target):
            source = source[: match.start()] + " " + source[match.end() :]
            target = pattern.sub(" ", target, count=1)
    return source, target


_CITATION_SURNAME = r"(?:(?:van|de|von|der)\s+){0,2}[A-ZÀ-Þ][\w’'-]{1,41}"
_CITED_YEAR = r"(?:18|19|20)\d\d[a-z]?"
_DATED_CITATION_LIST = re.compile(
    rf"{_CITATION_SURNAME}(?:\s+(?:et al\.|and {_CITATION_SURNAME}))?"
    rf",\s*{_CITED_YEAR}(?:,\s*(?:{_CITED_YEAR}|[a-z])){{0,12}}"
)


def _mask_shared_dated_citations(source, target):
    """Exclude unchanged multi-author parenthetical citations from prose checks."""
    if ";" not in source or not re.search(r"[\u3400-\u9fff]", target):
        return source, target
    for match in re.finditer(r"\(([^()]{24,1440})\)", source):
        citations = [part.strip() for part in match[1].split(";")]
        if len(citations) < 2 or not all(
            _DATED_CITATION_LIST.fullmatch(p) for p in citations
        ):
            continue
        # Chinese typography often widens the separating semicolons
        # without changing the names, spelling or order of the years.
        comparable = target.translate(str.maketrans("；，", ";,"))
        pattern = re.compile(
            r"\s*;\s*".join(
                r"\s*,\s*".join(re.escape(field.strip()) for field in part.split(","))
                for part in citations
            )
        )
        found = list(pattern.finditer(comparable))
        if source.count(match[1]) == 1 and len(found) == 1:
            begin, end = found[0].span()
            source = source.replace(match[1], " ")
            target = target[:begin] + " " + target[end:]
    return source, target


def has_suspicious_english_residue(source: str, target: str) -> bool:
    """Return whether translated prose conservatively looks left in English."""

    # A model can splice letters from an unrelated script into a Chinese
    # word. They can also render as missing glyphs in the target PDF.
    # Keep text actually present in the input, Greek notation, and isolated
    # symbols. Apply the same check when reading a cached response.
    for item in re.finditer(
        r"[\u0400-\u052f\u0600-\u06ff\u0900-\u0dff\u0e00-\u0eff]{2,}",
        target,
    ):
        if (
            item[0] not in source
            and sum(ch.isalpha() for ch in item[0]) >= 2
            and any(
                0 <= i < len(target) and _is_cjk_ideograph(target[i])
                for i in (item.start() - 1, item.end())
            )
        ):
            return True
    if re.search(r"\b(?:thanks?|acknowledg\w*)\b", source, re.I) and re.search(
        r"[\u3400-\u9fff]", target
    ):
        # Initials like A. and I. and parts of an accented name (Do{v0}...)
        # can look like grammatical words. Match the people first, then
        # check the surrounding prose, including the reason for the thanks.
        # Do not combine isolated capitalized phrases from later sentences
        # (e.g. a government disclaimer) into an apparent name list.
        groups = []
        for match in _ACKNOWLEDGED_PERSON.finditer(source):
            if not groups or not re.fullmatch(
                r"\s*(?:[,;]\s*(?:and\s+)?|and|&)\s*",
                source[groups[-1][-1].end() : match.start()],
            ):
                groups.append([])
            groups[-1].append(match)
        people = [
            re.sub(r"\s+", "", m[0])
            for group in groups
            if len(group) >= 3
            for m in group
        ]
        if people:
            names = set(people)

            def normalized(m):
                return re.sub(r"\s+", "", m[0])

            observed = [
                normalized(m)
                for m in _ACKNOWLEDGED_PERSON.finditer(target)
                if normalized(m) in names
            ]
            if observed != people:
                return True

            def mask(m):
                return " " if normalized(m) in names else m[0]

            source = _ACKNOWLEDGED_PERSON.sub(mask, source)
            target = _ACKNOWLEDGED_PERSON.sub(mask, target)
    source, target = _mask_named_organizations(source, target)
    source, target = _mask_shared_dated_citations(source, target)
    clean_source = _strip_non_prose(source)
    clean_target = _strip_non_prose(target)
    source_words = _english_words(clean_source)
    target_words = _english_words(clean_target)
    if _is_near_source_copy(
        clean_source,
        clean_target,
        source_words,
    ):
        return True
    return (
        _has_shared_english_clause(source_words, target_words)
        or _is_target_only_english_prose(clean_target, target_words)
        or _has_embedded_english_grammar_glue(clean_source, clean_target)
        or _has_untranslated_mathematical_prose(clean_source, clean_target)
        or _has_broken_statistical_abbreviation(source, target)
    )


def _has_untranslated_mathematical_prose(source: str, target: str) -> bool:
    """Catch short mathematical prose without treating names as translatable.

    These source-matched forms are lower-case property words, numbered internal
    statement references, and quoted labels made wholly of ordinary scientific
    words. External citation locators retain their original bibliographic form.
    """
    if not any(_is_cjk_ideograph(char) for char in target):
        return False
    if re.search(
        r"\b(?:in|from)\s+(?:fig(?:ure)?s?|tables?|eq(?:uation)?s?)\.?\s+",
        source,
        re.I,
    ) and re.search(
        r"(?<![A-Za-z])(?:[Ii]n|[Ff]rom)\s*(?:图|表|式|方程|公式)\s*[\d{（(]",
        target,
    ):
        return True
    for word in ("sharp", "sharpness", "million", "billion"):
        pattern = rf"(?<![A-Za-z]){word}(?![A-Za-z])"
        if re.search(pattern, source) and re.search(pattern, target):
            return True

    citation = re.compile(r"\[\s*\d+(?:\s*[-–,]\s*\d+)*\s*,[^\]\r\n]*\]")
    source_references = citation.sub(" ", source)
    target_references = citation.sub(" ", target)
    statement = re.compile(
        r"\b(?:theorem|lemma|proposition|corollary|definition|assumption|remark)"
        r"\s+(?:[A-Za-z]\.)?\d+(?:\.\d+)*(?![A-Za-z0-9])",
        re.IGNORECASE,
    )
    normalized_source = {
        match.group().casefold() for match in statement.finditer(source_references)
    }
    if any(
        match.group().casefold() in normalized_source
        for match in statement.finditer(target_references)
    ):
        return True

    # A closed vocabulary excludes product, author and method names, while
    # quotes identify the complete local problem label rather than an arbitrary
    # technical phrase embedded in the surrounding sentence.
    scientific_label_words = {
        "covariance",
        "matrix",
        "vector",
        "signal",
        "phase",
        "sparse",
        "low-rank",
        "estimation",
        "recovery",
        "sensing",
        "retrieval",
    }
    quote = re.compile(r"""["“‘'](?P<label>[A-Za-z][A-Za-z0-9 -]{2,80})["”’']""")
    for match in quote.finditer(source):
        label = match.group("label").strip()
        content = re.sub(r"\s+(?:[IVXLCDM]+|\d+)\s*$", "", label)
        words = tuple(word.casefold() for word in _ENGLISH_WORD_RE.findall(content))
        if len(words) < 2 or not all(word in scientific_label_words for word in words):
            continue
        pattern = (
            r"(?<![A-Za-z])"
            + r"\s+".join(re.escape(word) for word in label.split())
            + r"(?![A-Za-z0-9])"
        )
        if re.search(pattern, target, re.IGNORECASE):
            return True
    return False


def _has_broken_statistical_abbreviation(source: str, target: str) -> bool:
    """Reject a qualifier that separates a Chinese verb from its operand.

    A condition may legitimately move before the qualifier in Chinese, leaving
    the abbreviation at a complete sentence end. Reject only when an incomplete
    verb precedes the stop and the original following operand still follows it.
    """
    operand = r"(?:[A-Z]{2,}\s*)?(?:\{\{v\d+\}\}|\{v\d+\})"
    for start, end in statistical_abbreviation_spans(source):
        following_operand = re.match(r"\s*,?\s*(" + operand + r")", source[end:])
        if following_operand is None:
            continue
        expected_operand = re.sub(r"\s+", "", following_operand.group(1))
        letters = re.findall(r"[a-z]", source[start:end])
        prefix = r"\b" + r"\.\s*".join(letters)
        for match in re.finditer(prefix + r"\.?\s*[。！？]", target):
            preceding = target[: match.start()].rstrip()
            if not re.search(r"(?:设|令|取|选取|选择|设置|采样|抽取)\s*$", preceding):
                continue
            actual_operand = re.match(r"\s*(" + operand + r")", target[match.end() :])
            if (
                actual_operand is not None
                and re.sub(r"\s+", "", actual_operand.group(1)) == expected_operand
            ):
                return True
    return False


def has_unchanged_translatable_english(
    source: str,
    target: str,
    *,
    minimum_words: int = 1,
) -> bool:
    """Return whether a translation is an unchanged English source fallback.

    This check is intentionally separate from the broader residue heuristic.
    Short headings and captions may contain too little grammar for that heuristic,
    but an exact source copy must still never become a successful ``ROLE_TRANSLATE``
    cache entry.  Read-only formula/layout tokens and identifiers are removed before
    comparison.  Pure all-capital abbreviations and one-token model identifiers are
    conservatively exempt because translating them would normally be incorrect.
    """

    clean_source = _strip_non_prose(source).strip()
    clean_target = _strip_non_prose(target).strip()
    normalized_source = _normalize_visible_text(clean_source)
    normalized_target = _normalize_visible_text(clean_target)
    if not normalized_source or normalized_source != normalized_target:
        return False
    source_words = tuple(_ENGLISH_WORD_RE.finditer(clean_source))
    if len(source_words) < max(1, minimum_words):
        return False
    return not _is_preserved_english_identifier(clean_source)


_TITLE_UNIT_ALIASES = {
    # Include the denominator before the bare power units. Otherwise
    # "qubit" looks like residual prose and a lost denominator goes unseen.
    **{
        f"{prefix}W/{label}": f"{prefix.replace('µ', 'μ')}W/{unit}"
        for prefix in ("m", "μ", "µ", "n", "p")
        for label, unit in (
            ("量子比特", "qubit"),
            ("通道", "channel"),
            ("Qubit", "qubit"),
            ("Channel", "channel"),
        )
    },
    **{
        unit: unit
        for unit in (
            "GS/s",
            "MS/s",
            "kS/s",
            "mW/qubit",
            "μW/qubit",
            "nW/qubit",
            "pW/qubit",
            "mW/channel",
            "μW/channel",
            "nW/channel",
            "pW/channel",
        )
    },
    "µW/qubit": "μW/qubit",
    "µW/channel": "μW/channel",
    "千赫兹": "kHz",
    "兆赫兹": "MHz",
    "吉赫兹": "GHz",
    "太赫兹": "THz",
    "千赫": "kHz",
    "兆赫": "MHz",
    "吉赫": "GHz",
    "太赫": "THz",
    "纳米": "nm",
    "微米": "μm",
    "µm": "μm",
    "毫瓦": "mW",
    "微瓦": "μW",
    "µW": "μW",
    "纳瓦": "nW",
}

# A page-level check must also handle SI values in body text and captions.
# Reuse the title aliases, and keep prefix case (mW and MW are different).
_UNIT_ALIASES = {
    **_TITLE_UNIT_ALIASES,
    **{
        spelling: symbol
        for base, symbol in (
            ("hertz", "Hz"),
            ("kilohertz", "kHz"),
            ("megahertz", "MHz"),
            ("gigahertz", "GHz"),
            ("terahertz", "THz"),
        )
        for spelling in (base, base.capitalize())
    },
    "milliseconds": "ms",
    "seconds": "s",
    "second": "s",
    "millisecond": "ms",
    "microseconds": "μs",
    "microsecond": "μs",
    "nanoseconds": "ns",
    "nanosecond": "ns",
    "hours": "h",
    "hour": "h",
    "Ω": "Ω",
    "纳安": "nA",
    "小时": "h",
    "小時": "h",
    "秒": "s",
    "毫秒": "ms",
    "微秒": "μs",
    "纳秒": "ns",
    "皮秒": "ps",
    "厘米": "cm",
    "毫米": "mm",
    "毫伏": "mV",
    "微伏": "μV",
    "dBc": "dBc",
    "赫兹": "Hz",
}
_FORMULA_UNIT_SUFFIX = re.compile(r"[ \t\u00a0]*(\{v\d+\})")
_UNIT_AFTER_VALUE = re.compile(
    r"[ \t\u00a0]*[-‐‑]?[ \t\u00a0]*(?P<unit>"
    + "|".join(map(re.escape, sorted(_UNIT_ALIASES, key=len, reverse=True)))
    + r"|[fpnμµumckMGT]?(?:Hz|m|s|V|W|A|J|K|Pa|mol|eV|F|Ω|g)|°[CF]|dBm?|e?[ÅÅ]|h)"
    r"(?![A-Za-z0-9_])"
)


def unit_after_value(text: str, position: int) -> str | None:
    """Read one explicit unit at a verified numeric boundary."""
    match = _UNIT_AFTER_VALUE.match(text, position)
    if match:
        unit = _UNIT_ALIASES.get(match["unit"], match["unit"])
        # The angstrom sign and Latin A with a ring are canonically
        # equivalent. Do not drop the electron charge or unit exponent.
        return re.sub(r"^[µu](?=.)", "μ", unicodedata.normalize("NFC", unit))
    return None


_TITLE_VALUE_UNIT = re.compile(
    r"(?<![A-Za-z0-9.])(?P<low>\d+(?:\.\d+)?)"
    r"(?:\s*(?:[-‐‑–—−~～至到]|-?to-?)\s*(?P<high>\d+(?:\.\d+)?))?"
    r"\s*[-‐‑]?\s*(?P<unit>"
    + "|".join(dict.fromkeys([*_TITLE_UNIT_ALIASES, *_TITLE_UNIT_ALIASES.values()]))
    + r")(?![A-Za-z])"
)


def _title_measurements(text: str) -> Counter:
    """Keep values bound to case-sensitive units, even if clauses move."""
    return Counter(
        (
            Decimal(match["low"]),
            Decimal(match["high"]) if match["high"] else None,
            _TITLE_UNIT_ALIASES.get(match["unit"], match["unit"]),
        )
        for match in _TITLE_VALUE_UNIT.finditer(text)
    )


def _canonical_power_denominators(text: str) -> str:
    """Canonicalize Chinese per-device units locally, retaining each value."""
    units = r"(?:m|µ|μ|n|p)W"
    denominators = {"量子比特": "qubit", "通道": "channel"}
    for chinese, latin in denominators.items():
        text = re.sub(
            rf"(?<=\d)(\s*{units})\s*[/／]\s*{chinese}",
            rf"\1/{latin}",
            text,
        )
        text = re.sub(
            rf"每个?{chinese}\s*(\d+(?:\.\d+)?\s*{units})(?![A-Za-z/])",
            rf" \1/{latin}",
            text,
        )
    return text


def has_suspicious_reference_title_residue(source: str, target: str) -> bool:
    """Apply a stricter complete-or-preserve gate to a cited work title.

    Author, venue, DOI, and page fields are outside the structured title payload,
    so a two-word source clause left inside an otherwise Chinese title is a
    partial translation rather than legitimate bibliography metadata.  Proper
    names and short technical terms below that threshold remain conservative.
    """

    # An isolated role in a reference sometimes comes back twice, first
    # as a noun and then inside its agent form. Re-request the full title
    # instead of editing a possible repetition in the source.
    if re.search(r"(贡献|貢獻|参与|參與|志愿|志願)\1者", target):
        if (
            len(
                re.findall(
                    r"\b(?:contribut\w+|particip\w+|volunteer\w*)\b", source, re.I
                )
            )
            == 1
        ):
            return True
    # A new lower-case English clause can evade an overlap-only check when
    # none of its content words appear in the cited title.
    if re.search(r"[\u3400-\u9fff]", target):
        for phrase in re.finditer(
            r"(?<![A-Za-z])(?:[a-z]{2,}\s+){4,}[a-z]{2,}(?![A-Za-z])", target
        ):
            if re.search(
                r"\b(?:of|by|at|in|on|from|and|with|the|for)\b", phrase[0]
            ) and " ".join(phrase[0].split()) not in " ".join(source.lower().split()):
                return True
    # Adjacent unit symbols in the English token stream (GHz, mW, ...)
    # can look like an untranslated phrase. Only mask verified pairs.
    if re.search(r"[\u3400-\u9fff]", target):
        measurements = _title_measurements(source)
        if measurements:
            if re.search(r"W/(?:[Qq]ubit|[Cc]hannel)\b", source):
                target = _canonical_power_denominators(target)
            if measurements != _title_measurements(target):
                return True
            source = _TITLE_VALUE_UNIT.sub(" ", source)
            target = _TITLE_VALUE_UNIT.sub(" ", target)
    source, target = mask_title_identifiers(source, target)
    if has_unchanged_translatable_english(
        source,
        target,
    ) or has_suspicious_english_residue(source, target):
        return True

    clean_source = _strip_non_prose(source)
    clean_target = _strip_non_prose(target)
    clean_source, clean_target, damaged_identifier = _mask_reference_identifiers(
        clean_source, clean_target
    )
    if damaged_identifier:
        return True
    source_matches = tuple(_ENGLISH_WORD_RE.finditer(clean_source))
    source_words = tuple(match.group(0).casefold() for match in source_matches)
    target_matches = tuple(_ENGLISH_WORD_RE.finditer(clean_target))
    target_words = tuple(match.group(0).casefold() for match in target_matches)
    preserved_product_name = _preserved_reference_product_name(
        clean_source,
        clean_target,
    )
    preserved_product_words = (
        _english_words(preserved_product_name)
        if preserved_product_name is not None
        else ()
    )
    if (
        any(_is_cjk_ideograph(char) for char in clean_target)
        and len(target_matches) == 1
        and target_matches[0].group(0).islower()
        and target_words[0] in source_words
        and not _is_numeric_scientific_unit(clean_target, target_matches[0])
    ):
        # A reference-title payload contains no authors, venue, DOI, or other
        # bibliography metadata.  Consequently a lone ordinary lower-case word
        # copied into an otherwise CJK title is a partial translation, even
        # though it is too short for the general prose residue heuristic.
        return True
    if len(source_words) < 2 or len(target_words) < 2:
        return False
    matcher = difflib.SequenceMatcher(
        None,
        source_words,
        target_words,
        autojunk=False,
    )
    for block in matcher.get_matching_blocks():
        if block.size < 2:
            continue
        if (
            preserved_product_words
            and block.a == 0
            and block.b == 0
            and block.size == len(preserved_product_words)
            and source_words[: block.size] == preserved_product_words
        ):
            continue
        source_clause = tuple(
            match.group(0) for match in source_matches[block.a : block.a + block.size]
        )
        # A fully capitalized named entity with an acronym (for example
        # ``Google Quantum AI``) may legitimately remain in a Chinese title.
        named_entity = (
            all(word[:1].isupper() for word in source_clause)
            and any(word.isupper() for word in source_clause)
            # Title case alone does not make a device and its trailing
            # predicate a proper name (e.g. "CMOS Circuit Fabricated in").
            and not (
                block.a + block.size < len(source_words)
                and source_words[block.a + block.size]
                in {"in", "on", "by", "for", "with"}
                and re.fullmatch(r"[A-Z][a-z]{3,}(?:ed|ing)", source_clause[-1])
            )
            and not _has_function_words(
                tuple(word.casefold() for word in source_clause),
                1,
            )
        )
        scientific_acronyms = all(
            re.fullmatch(r"[a-z]{0,2}[A-Z]{2,}(?:-[A-Z]+)?", word)
            for word in source_clause
        ) and source_clause == tuple(
            match.group(0) for match in target_matches[block.b : block.b + block.size]
        )
        # Janus is a descriptor in the conventional material name. Require
        # a real multi-element formula and preserve its case and spelling.
        named_material = (
            len(source_clause) == 2
            and source_clause[0] == "Janus"
            and len(chemical_formula_elements(source_clause[1])) >= 3
            and source_clause
            == tuple(
                match[0] for match in target_matches[block.b : block.b + block.size]
            )
        )
        if not (named_entity or scientific_acronyms or named_material):
            return True
    return False


def _preserved_reference_product_name(source: str, target: str) -> str | None:
    """Return a narrowly certified, untranslated leading product/method name.

    Reference titles sometimes have the form ``Product name: translated
    explanation``.  Preserve that short name only when it is the complete
    colon-delimited lead, the explanation is visibly translated, and the title
    supplies an identifier signal: stylized casing/model syntax or conservative
    software-product morphology in its first token.  This avoids treating an
    ordinary multi-word English title prefix as a product.
    """

    source_match = _LEADING_REFERENCE_NAME_RE.match(source)
    target_match = _LEADING_REFERENCE_NAME_RE.match(target)
    if source_match is None or target_match is None:
        return None
    source_name = " ".join(source_match.group("name").split())
    target_name = " ".join(target_match.group("name").split())
    if source_name.casefold() != target_name.casefold():
        return None
    name_tokens = source_name.split()
    target_tokens = target_name.split()
    # A complete trailing version belongs to the name, but it cannot on its
    # own certify an ordinary title phrase as a software/product identifier.
    if re.fullmatch(r"v?\d+(?:\.\d+)*", name_tokens[-1], re.IGNORECASE):
        name_tokens = name_tokens[:-1]
        target_tokens = target_tokens[:-1]
    name_words = tuple(_ENGLISH_WORD_RE.finditer(" ".join(name_tokens)))
    if (
        not 1 <= len(name_words) <= 2
        or len(name_tokens) != len(name_words)
        or any(
            token.casefold() in _FUNCTION_WORDS
            for token in (match.group(0) for match in name_words)
        )
        or any(_MODEL_IDENTIFIER_RE.fullmatch(token) is None for token in name_tokens)
    ):
        return None
    source_description = source_match.group("description")
    target_description = target_match.group("description")
    if len(_ENGLISH_WORD_RE.findall(source_description)) < 3 or not any(
        _is_cjk_ideograph(char) for char in target_description
    ):
        return None
    name_has_identifier = any(
        _is_stylized_identifier_token(token) for token in name_tokens
    ) or _is_software_product_brand(name_tokens[0])
    # Bibliographies often sentence-case an acronym-bearing name.  Accept a
    # canonicalized two-letter acronym only in this complete, short,
    # colon-delimited name; ordinary function words and mere Title Case fail.
    if not name_has_identifier and name_tokens[0][:1].isupper():
        name_has_identifier = any(
            len(token) == 2
            and token.isalpha()
            and token.isupper()
            and token.casefold() not in _FUNCTION_WORDS
            and token.casefold()
            not in {"am", "be", "do", "go", "me", "my", "no", "oh", "so", "up", "us"}
            for token in target_tokens
        )
    if not name_has_identifier:
        return None
    return source_name


def _mask_reference_identifiers(source: str, target: str) -> tuple[str, str, bool]:
    """Remove only source-anchored complete model/software identifiers.

    This supplies lexical units to the residue checker, not permission to keep
    surrounding English prose.  An extension or version changed by translation
    does not match, and source-only fragments cannot be masked.
    """
    if not any(_is_cjk_ideograph(char) for char in target):
        return source, target, False
    source_lead = _LEADING_REFERENCE_NAME_RE.match(source)
    if source_lead:
        version = re.search(
            r"\bv?\d+\.\d+(?:\.\d+)*$", source_lead.group("name"), re.IGNORECASE
        )
        if (
            version
            and re.search(
                r"(?<![\d.])v?" + re.escape(version[0].lstrip("vV")) + r"(?![\d.])",
                target,
                re.IGNORECASE,
            )
            is None
        ):
            return source, target, True
    patterns = (
        re.compile(
            r"(?<![A-Za-z0-9_])(?P<name>[A-Z][A-Za-z0-9]{1,12}-\d+(?:\.\d+)*"
            r"\s+(?:tiny|small|base|medium|large|xl|xxl))"
            r"(?=\s*(?:$|[),;:.!?]))"
        ),
        re.compile(
            r"(?<=\s)(?P<name>[A-Za-z][A-Za-z0-9_]{2,}\s*\.\s*[a-z]{2,3})"
            r"(?=\s*(?:$|[),;:!?]))"
        ),
    )
    for pattern in patterns:
        for match in reversed(list(pattern.finditer(source))):
            name = match.group("name")
            is_dotted_software = "." in name and "-" not in name
            if is_dotted_software:
                left, extension = re.split(r"\s*\.\s*", name)
                if (
                    extension.casefold() in _FUNCTION_WORDS
                    or left.casefold() in _FUNCTION_WORDS
                    or re.search(
                        r"\b(?:with|using|via|and)\s*$",
                        source[: match.start()],
                        re.IGNORECASE,
                    )
                    is None
                ):
                    continue
            # Whitespace around a PDF-split dot and conventional casing may be
            # normalized, while every letter, digit, hyphen and dot must remain.
            parts = re.split(r"(\s+|\.)", name)
            expression = "".join(
                (
                    r"\s*"
                    if part.isspace()
                    else r"\s*\.\s*" if part == "." else re.escape(part)
                )
                for part in parts
            )
            candidates = list(
                re.finditer(
                    r"(?<![A-Za-z0-9_])" + expression + r"(?![A-Za-z0-9_])",
                    target,
                    re.IGNORECASE,
                )
            )
            if len(candidates) != 1:
                if is_dotted_software:
                    return source, target, True
                continue
            candidate = candidates[0]
            target = target[: candidate.start()] + " " + target[candidate.end() :]
            source = source[: match.start()] + " " + source[match.end() :]
    return source, target, False


def _is_software_product_brand(token: str) -> bool:
    letters = "".join(char for char in token if char.isalpha())
    folded = letters.casefold()
    return bool(
        letters[:1].isupper()
        and letters[1:].islower()
        and any(
            len(folded) > len(suffix) and folded.endswith(suffix)
            for suffix in _SOFTWARE_PRODUCT_SUFFIXES
        )
    )


def _is_stylized_identifier_token(token: str) -> bool:
    letters = "".join(char for char in token if char.isalpha())
    if not letters:
        return any(char.isdigit() for char in token)
    return bool(
        any(char.isdigit() for char in token)
        or any(char in "._+:/" for char in token)
        or letters.isupper()
        or any(char.isupper() for char in letters[1:])
    )


def _is_numeric_scientific_unit(text: str, match: re.Match[str]) -> bool:
    """Recognize an unchanged SI-style symbol only in an explicit value-unit pair."""

    if match.group(0).casefold() not in _SCIENTIFIC_UNIT_SYMBOLS:
        return False
    return (
        re.search(
            r"(?:\d(?:[\d.,]*\d)?|[)\]}])\s*$",
            text[: match.start()],
        )
        is not None
    )


def has_unchanged_reference_title_fragment(
    source: str,
    target: str,
    *,
    title_source: str | None = None,
    title_target: str | None = None,
) -> bool:
    """Reject an unchanged physical title fragment without harming proper names."""

    clean_source = _strip_non_prose(source).strip()
    clean_target = _strip_non_prose(target).strip()
    if (
        title_source is not None
        and title_target is not None
        and _normalize_visible_text(clean_source)
        == _normalize_visible_text(clean_target)
    ):
        product_name = _preserved_reference_product_name(
            _strip_non_prose(title_source),
            _strip_non_prose(title_target),
        )
        fragment_words = _english_words(clean_source)
        product_words = _english_words(product_name or "")
        if fragment_words and any(
            product_words[index : index + len(fragment_words)] == fragment_words
            for index in range(len(product_words) - len(fragment_words) + 1)
        ):
            return False

    if has_unchanged_translatable_english(
        source,
        target,
        minimum_words=2,
    ):
        return True
    words = tuple(match.group(0) for match in _ENGLISH_WORD_RE.finditer(clean_source))
    return bool(
        len(words) == 1
        and words[0].islower()
        and has_unchanged_translatable_english(source, target)
    )


def _is_preserved_english_identifier(text: str) -> bool:
    compact = text.strip()
    if any(char.isdigit() for char in compact) and _MODEL_IDENTIFIER_RE.fullmatch(
        compact
    ):
        return True

    words = tuple(match.group(0) for match in _ENGLISH_WORD_RE.finditer(text))
    if (
        not words
        or not all(word.isupper() for word in words)
        or any(word.casefold() in _FUNCTION_WORDS for word in words)
    ):
        return False
    if all(len(word) <= 4 for word in words):
        return True
    if len(words) != 1 or len(words[0]) > 8:
        return False
    # Product abbreviations such as PYEPR are longer than a classic three-letter
    # acronym but still do not look like an ordinary all-caps English word.
    return sum(character in "AEIOU" for character in words[0]) <= 1


def _strip_non_prose(text: str) -> str:
    stripped = text
    # Bare publisher URLs share the protected-literal grammar with rendering,
    # so their domain words cannot be mistaken for untranslated prose.
    for literal in reversed(list(iter_protected_literals(stripped))):
        stripped = stripped[: literal.start] + " " + stripped[literal.end :]
    for pattern in (
        _FENCED_CODE_RE,
        _INLINE_CODE_RE,
        _DISPLAY_DOLLAR_MATH_RE,
        _INLINE_DOLLAR_MATH_RE,
        _PAREN_MATH_RE,
        _BRACKET_MATH_RE,
        _FORMULA_PLACEHOLDER_RE,
        _INTERNAL_MARKER_RE,
        _EMAIL_RE,
        _URL_RE,
        _DOI_RE,
    ):
        stripped = pattern.sub(" ", stripped)
    return stripped


def _english_words(text: str) -> tuple[str, ...]:
    return tuple(match.group(0).lower() for match in _ENGLISH_WORD_RE.finditer(text))


def _is_near_source_copy(
    source: str,
    target: str,
    source_words: tuple[str, ...],
) -> bool:
    if len(source_words) < 4 or not _has_function_words(source_words, 1):
        return False
    # Numerical measurements are expected to survive verbatim. Long spectra or
    # tables can be >90% digits even after every prose label was translated;
    # judge textual copying using the linguistic content, not that numeric mass.
    normalized_source = _normalize_visible_text(re.sub(r"\d+", " ", source))
    normalized_target = _normalize_visible_text(re.sub(r"\d+", " ", target))
    if not normalized_source or not normalized_target:
        return False
    similarity = difflib.SequenceMatcher(
        None,
        normalized_source,
        normalized_target,
        autojunk=False,
    ).ratio()
    return similarity >= 0.9


def _normalize_visible_text(text: str) -> str:
    return " ".join(_VISIBLE_SEPARATOR_RE.sub(" ", text.casefold()).split())


def _has_shared_english_clause(
    source_words: tuple[str, ...],
    target_words: tuple[str, ...],
) -> bool:
    if len(source_words) < 6 or len(target_words) < 6:
        return False
    matcher = difflib.SequenceMatcher(
        None,
        source_words,
        target_words,
        autojunk=False,
    )
    return any(
        block.size >= 6
        and _has_function_words(
            source_words[block.a : block.a + block.size],
            2,
        )
        for block in matcher.get_matching_blocks()
    )


def _is_target_only_english_prose(
    target: str,
    target_words: tuple[str, ...],
) -> bool:
    """Reject a long English paraphrase even when it no longer copies the source."""

    if len(target_words) < 6 or not _has_function_words(target_words, 2):
        return False
    return sum(_is_cjk_ideograph(char) for char in target) <= 1


def _is_cjk_ideograph(char: str) -> bool:
    codepoint = ord(char)
    return (
        0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0x20000 <= codepoint <= 0x3134F
        or _is_cjk_compatibility_ideograph(char)
    )


def _has_embedded_english_grammar_glue(source: str, target: str) -> bool:
    """Detect one untranslated English predicate inside a CJK clause.

    Only a closed set of lower-case grammatical words is eligible, and the
    identical inflected word must occur in the source prose.  Requiring any CJK
    in the same clause catches a copula separated from Chinese by a legitimately
    preserved term (for example ``is transmon 结处``), while the lower-case and
    source-membership requirements keep author names, journal names, product
    identifiers, and ordinary retained Latin terminology out of this narrow
    safety net.
    """

    if not any(_is_cjk_ideograph(char) for char in target):
        return False
    source_words = set(_english_words(source))
    for match in _ENGLISH_WORD_RE.finditer(target):
        word = match.group(0)
        normalized = word.casefold()
        if (
            word != normalized
            or normalized not in _EMBEDDED_ENGLISH_GRAMMAR_GLUE
            or normalized not in source_words
        ):
            continue
        if normalized == "on" and (
            re.search(r"['\"‘“]\s*$", target[: match.start()])
            or re.match(r"\s*['\"’”]", target[match.end() :])
            or re.match(r"\s*/\s*off\b", target[match.end() :], re.IGNORECASE)
            or re.search(
                r"(?<![A-Za-z])off\s*/\s*$", target[: match.start()], re.IGNORECASE
            )
        ):
            # Quoted device-state labels and on/off pairs are identifiers,
            # unlike a stray source preposition in translated prose.
            continue
        clause_start = _last_clause_boundary(target, 0, match.start())
        clause_end = _next_clause_boundary(target, match.end(), len(target))
        left = target[clause_start : match.start()]
        right = target[match.end() : clause_end]
        left_has_cjk = any(_is_cjk_ideograph(char) for char in left)
        right_has_cjk = any(_is_cjk_ideograph(char) for char in right)
        if left_has_cjk or right_has_cjk:
            return True
    return False


def _last_clause_boundary(text: str, start: int, end: int) -> int:
    boundaries = tuple(_CLAUSE_BOUNDARY_RE.finditer(text, start, end))
    return boundaries[-1].end() if boundaries else start


def _next_clause_boundary(text: str, start: int, end: int) -> int:
    boundary = _CLAUSE_BOUNDARY_RE.search(text, start, end)
    return boundary.start() if boundary is not None else end


def _has_function_words(words: tuple[str, ...], minimum: int) -> bool:
    # Repeated author initials such as ``A. Blais, A. Petrescu, A. Eickbusch``
    # tokenize as several copies of the English article ``a``.  Counting distinct
    # function words keeps such preserved personal-name lists from masquerading as
    # an untranslated clause while real prose still supplies multiple grammatical
    # signals (for example ``the``, ``of`` and ``is``).
    return len({word for word in words if word in _FUNCTION_WORDS}) >= minimum
