"""Conservative quality checks for translated prose."""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections import Counter
from decimal import Decimal

from pdf2zh.line_breaking import iter_protected_literals
from pdf2zh.source_segmentation import statistical_abbreviation_spans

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
    for symbol in re.findall(r"\b[A-Z][a-z]/[A-Z][a-z]\b", source):
        if not all(s in _CHEMICAL_ELEMENTS for s in symbol.split("/")):
            continue
        if target.count(symbol) != source.count(symbol):
            return None
        source, target = source.replace(symbol, " "), target.replace(symbol, " ")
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
    """Recognize closed velocity and CYP-abundance units with outer punctuation."""
    punctuation = r"[\s()[\]{},.;:!?（）［］，。；：！？]*"
    if re.fullmatch(r"\s*(?:\{v\d+\}|\{\{v\d+\}\})?\s*[kMG]?Hz[.,;)]?\s*", text):
        return True
    return (
        re.fullmatch(
            rf"{punctuation}(?:(?:mm|cm|m)\s*/\s*s|pmol\s+CYP\s*/\s*mg\s+HLM){punctuation}",
            text,
        )
        is not None
    )


def is_math_expression_only(text: str) -> bool:
    """Recognize a closed mathematical operator expression around PDF formulas."""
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
        shift = re.search(
            r"(?:Stark|斯塔克)[^。！？；]{0,12}?(?:频移|頻移|位移)", target, re.I
        )
        citation = target.find(shift_citation[1])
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
    if re.search(r"…|⋯|\.{3}", target) and not re.search(r"…|⋯|\.{3}", source):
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
    concepts = (
        (
            r"\bcan\s+be\s+(?:extracted|obtained|derived)\s+from\b",
            r"提取|抽取|获取|獲取|得到|获得|獲得|导出|導出|求得|求出|确定|確定|推算|计算|計算|反推",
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


def has_suspicious_english_residue(source: str, target: str) -> bool:
    """Return whether translated prose conservatively looks left in English."""

    source, target = _mask_named_organizations(source, target)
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


def has_suspicious_reference_title_residue(source: str, target: str) -> bool:
    """Apply a stricter complete-or-preserve gate to a cited work title.

    Author, venue, DOI, and page fields are outside the structured title payload,
    so a two-word source clause left inside an otherwise Chinese title is a
    partial translation rather than legitimate bibliography metadata.  Proper
    names and short technical terms below that threshold remain conservative.
    """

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
        if not (named_entity or scientific_acronyms):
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
