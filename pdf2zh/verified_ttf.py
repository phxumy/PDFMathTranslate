"""Lookup of independently confirmed glyphs for embedded Type 0 PDF subsets.

Match the family, design units and decoded glyf records. Glyph numbers,
font resource labels and document titles are never enough to infer text.
"""

from __future__ import annotations

import hashlib
from io import BytesIO
import re

from fontTools.ttLib import TTFont, TTLibError
from pdfminer.cmapdb import CMapParser, FileUnicodeMap

# Only digests and Unicode values, no embedded fonts or outlines.
_OUTLINES = {
    ("CambriaMath", 2048): {
        "004f8fb0b0001e410fb9860b": "G",
        "051500d5855c9f24a7d11ca1": "+",
        "064f7a08623c3dc5a9c47027": "c",
        "065fcee37efc9f3199aa3c45": "s",
        "07145b8e8b25588792832434": "g",
        "08a0ac1f71fa1f3af3c0484d": "−",
        "09ea22b377c646d6604d0c06": "S",
        "13704b4e11da4f91d5882bb9": "1",
        "138cd1988abf944fab0cb89a": "e",
        "16de5678420499e9d2981bf9": ">",
        "1a794272b8a0c13b5a334513": "x",
        "1c8d9cbcdfdbad38da863b88": "e",
        "39c4263f8754a7e1459cd281": "n",
        "3ae4f9c965eb76b38aca3d93": "A",
        "41447490c96843594b70d876": "I",
        "44083a2d07849b5967d266c4": "μ",
        "54216ca41d88f629352b87ea": "r",
        "56c5ca9c0e67baa490d381bb": "o",
        "57f9094328eef14d4f10e4ce": "a",
        "587d2885f35d31b94c15e767": "e",
        "5e6053fc31f8efa78d6733d0": "(",
        "633c1ed888a240ed0faf28a6": "S",
        "677df4afc6e271fa1299696f": "1",
        "6cdf2e2ed590334b84faec56": "e",
        "6d81888f51adb40272cb5517": "V",
        "76f3a48fb09f80997afcf942": "G",
        "7a455c5f61952d72d9fe7e4f": "[",
        "8071b1bebe21ef7046d5f621": "e",
        "824ace351fa6f54cdf4fad41": "f",
        "880ffe2f5e67e3fbb9f8cf1f": "2",
        "8a9349837b6968dd187ac002": ")",
        "8ae53274f6930796bb274866": "H",
        "8dae6cef3378e0a0a6297328": "i",
        "91a870c42d9f8497649b3315": "v",
        "91f097564c59a39d8ce26f5e": "s",
        "9450167fc4e8cc6bf4270c6b": "b",
        "976048873a2f35918b842ea6": "o",
        "9a9e8b6e0e4347dba4683a2a": "C",
        "9ef918595e5366600cb933dc": "+",
        "9f392184ebd5cfaebba9ddfd": "μ",
        "9ffe23719f143a868336bc44": "S",
        "a4664e4a0ca4e34f07ccbf58": "−",
        "ad46f92a5fd0fa74c6ab772d": "t",
        "ae4c36e00d386db116141752": "2",
        "b10af52f31670cddd28b4c38": "E",
        "b4c0c60193724d1dfbc4ce66": "V",
        "c52ee38e90f3a4919d1a20a0": "a",
        "c56c58135d82a09d9cadc869": "p",
        "c6588eeef1e8f9e9e4a01fd6": "(",
        "c67778f94b496567cff66693": "r",
        "c7fd979f7affba757e56bbba": "m",
        "d0cdb5f6e90a217ee800ef1c": "π",
        "d4c7066b5e79f4bc46d50c9f": "t",
        "dbae8e003d572c3cce84007d": "i",
        "dbed8f6a3fceead8a74f3f5c": "x",
        "dd1b902684129d6a20e1129b": "F",
        "deba0713c6ecc16733713e9b": "N",
        "df21a1f246f889aa454e5fd9": "γ",
        "e1ecbd60069117da5a816c96": "T",
        "eb5b6c1e99ba512d88b8beac": "f",
        "ec7fe6076bd0b24dfbb8e52f": "W",
        "edf1bed96f3f3d3d7b4ed6d7": "]",
        "f260eecd4ebb39a88fb23c38": "f",
        "f5f5b1279e25cbd302e5a999": "t",
        "f95ab0a131ec9a3b99725b58": "L",
        "f96fcb3faeb95878f7a87a2b": ")",
    },
    ("ArialMT", 2048): {
        "05630bb6bcfd35f3787bde64": "b",
        "124d43ef20e7301bd3cff120": "6",
        "13ac6b03d2ced9fd1ef6bfe7": "H",
        "24d768e61caf06fb30576fab": "5",
        "26f078803d2ec427dbdf1972": "o",
        "27ee528ca6d2987d23b52f18": "3",
        "2898744a438981a16da376a1": "i",
        "29d2a193ad7fd828f9630d69": "q",
        "2b101dc545ec515cb9270e2a": "r",
        "34eed9f39bb20c85426fdb1d": "A",
        "39d25e950aee5b7887c5b870": "4",
        "3eea33d666b4ce137ec23b19": "(",
        "41dae5670d110577deecbd0a": "s",
        "4eceb193f93b5b27c5fbda2f": "u",
        "4f4d0cfd7326daadf6c0c0cd": "-",
        "53107875d1f13beceaa22adf": "d",
        "5656fd56c854a759b7af3983": "8",
        "569c3076eefe7b601bcdc025": "G",
        "591a190cdf9e3d14dbc6eb95": "y",
        "5cb6d62f045a7080240edcdb": "9",
        "5ee59ade074eb389eb7578af": ".",
        "69625610b4bf070c0f740312": "7",
        "6cbe4a41ec272e924e85d910": "n",
        "8069730cc151d37df5b1de4f": "e",
        "96b0c5af43cebb3980b7776b": "0",
        "973a1679c05e7743accf16c8": "1",
        "9a6b4a35d49495dd2cbfd67a": "m",
        "9b3f0c3f9a95cfc6d25be705": "t",
        "9ce18f9afa304d4a1c8f6d16": "a",
        "a1420955da3bd9994e011c11": "2",
        "af7b93a0c9cfa6492c429199": "l",
        "b851ee52da3bedc84113e7a6": "T",
        "d461c810d750b1026fb156a4": ",",
        "dd479eb7dc71969887e3e6ce": "c",
        "e50aa7fc1cf0141c5a7cbaef": "V",
        "e7547a899c6148bdcb91e708": ")",
        "e7550870e84aa4f610798fd4": "g",
        "f23878f5f79d857eb6e6023a": "v",
    },
    ("EuclidMathOne", 1000): {
        "2e00840a117dd78bd558fe7b": "ℱ",
        "5643f5d65d0e29c0d91a3111": "ℬ",
        "63c049bd3cafc928caa76d34": "𝒯",
        "6be45ed21181fdc694c3b6a4": "𝒜",
        "702280a5c06f061618cb699e": "𝒮",
        "7a926a8336f4d77558af0fc8": "ℋ",
        "93618ab82536d8217f09e301": "ℏ",
        "a90817b344aea82d2d81e938": "𝒞",
        "ab50ea5720c360e35b8722ca": "ℐ",
        "cc5a62a7662431fa03fffe75": "𝒟",
    },
    ("EuclidExtra", 1000): {
        "029e3aae5b465a9878e82f82": "⋅",
        "0b1aa7fac5c02da844474436": "‖",
        "3ffd5c51f0562923eb1dbef2": "↦",
        "483f015ddb4ee1793ee94026": "≫",
        "5cecb7648664c1d580ee47b8": "≪",
        "fed10c8f3e90cef85f59aa43": "ˆ",
        "a6f5de422ff6f71d972e7a54": "≃",
    },
    ("EuclidMathTwo", 1000): {
        "0eea523d9ad7a9168cd80a64": "≲",
        "6d07421111ca8cdcfb246162": "≳",
    },
    ("EuclidSymbol-Italic", 1000): {
        "65d2b394f3ff0c1697e67e4f": "α",
        "80de5efa5db3fd1028d9f0a4": "δ",
        "621d4c564820033eff8bced2": "λ",
        "54894b2c4941c87fc35eaaa4": "μ",
    },
    ("EuclidSymbol", 1000): {
        "92c909e97961475d5222cbba": "−",
        "37b28f6ae75514559e41a848": "Δ",
        "8731d3729f1f716f9cff72ea": "Φ",
        "604cc48f2615c44ae5b55b46": "Σ",
        "07f951e357445e0da955ac39": "°",
        "a2aff39ebed94e332b82e8cb": "×",
        "016de36df2571c420611c8b7": "Π",
        "44ddbad9c2da46bba132d3d5": "↑",
        "96b488a9211d17a9e9e80bb2": "∠",
        "d5cd2fd49125a0b177f33f1a": "±",
        "f122cbf04222480be38229a6": "↓",
    },
    ("Calibri", 2048): {
        "4185daa1d09a32983ee93bc2": "ft",
    },
    ("SymbolMT", 2048): {
        "4b8f3e961f242d7d8d389061": "≤",
        "6b162870b27207429d7db853": "<",
        "6c93d5f63d005d7a4666ee95": "∑",
        "6cb0b1624f257d41a844b661": "⟩",
        "82564a245d85d1b692a4b159": "}",
        "935fe58b69d30fc78b2c3f0a": "{",
        "af6fec42467844074fef24af": "⊗",
        "c11bc5bc834ba7ee2070ffe4": "∞",
        "c929d158996397187854c4d5": "≡",
        "d74c5f13b33e3d64843cc335": "⟨",
    },
}
_BLANKS = {
    "29aeeeb90c452019dca4fcd61ad119a3ee804274987fb8a2b8a34bcb75d316f2": 14,
    "d59a76dcaa2b83b1d09df3c3dea36b8eb6a94edafe68cb870fc05334e69dc080": 12,
}


def _stream(document, ref):
    return document.xref_stream(int(ref.split()[0]))


def _encoding(document, xref):
    """Require a literal horizontal identity mapping for the input bytes."""
    kind, ref = document.xref_get_key(xref, "Encoding")
    if (kind, ref) == ("name", "/Identity-H"):
        return 2
    if kind == "xref":
        data = _stream(document, ref)
        if (
            data
            and len(data) < 4096
            and b"/OneByteIdentityH" in data
            and b"usecmap" not in data
            and b"begincidchar" not in data
            and data.count(b"begincidrange") == 1
            and re.search(
                rb"1\s+begincidrange\s*<00>\s*<[fF]{2}>\s*0\s*endcidrange", data
            )
            and re.search(rb"/WMode\s+0\b", data)
        ):
            return 1
    return 0


def _cid_map(document, xref, width):
    kind, array = document.xref_get_key(xref, "DescendantFonts")
    if kind == "xref":
        array = document.xref_object(int(array.split()[0]))
    one = re.fullmatch(r"\s*\[\s*(\d+)\s+\d+\s+R\s*\]\s*", array)
    if not one:
        return None
    child = int(one[1])
    if document.xref_get_key(child, "Subtype") != ("name", "/CIDFontType2"):
        return None
    kind, value = document.xref_get_key(child, "CIDToGIDMap")
    if kind == "name" and value == "/Identity":
        return range(1 << (8 * width))
    if kind == "xref":
        data = _stream(document, value)
        if not data or len(data) % 2 or len(data) > 131072:
            return None
        return [
            int.from_bytes(data[i : i + 2], "big")
            for i in range(0, min(len(data), 2 << (8 * width)), 2)
        ]
    return None


def _existing(data, width):
    if not data or len(data) > 32768 or b"usecmap" in data:
        return None
    unit = rb"<[a-fA-F0-9]{" + str(width * 2).encode() + rb"}>"
    if not re.search(
        rb"1\s+begincodespacerange\s*"
        + unit
        + rb"\s*"
        + unit
        + rb"\s*endcodespacerange",
        data,
    ):
        return None
    # Avoid expanding a large or malformed range while inspecting an
    # optional text map. Only simple two- or four-digit CIDs are accepted.
    if data.count(b"begincodespacerange") != 1 or data.count(b"begincmap") != 1:
        return None
    ranges = re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S)
    if len(ranges) != data.count(b"beginbfrange"):
        return None
    budget = 0
    for group in ranges:
        for line in group.strip().splitlines():
            row = re.fullmatch(
                rb"\s*(<[\da-fA-F]+>)\s*(<[\da-fA-F]+>)\s*(?:<[\da-fA-F]+>|\[(?:\s*<[\da-fA-F]+>\s*)+\])\s*",
                line,
            )
            if not row or any(len(s) != 2 + 2 * width for s in row.groups()):
                return None
            count = int(row[2][1:-1], 16) - int(row[1][1:-1], 16) + 1
            budget += count
            if count <= 0 or budget > 4096:
                return None
    mapping = FileUnicodeMap()
    CMapParser(mapping, BytesIO(data)).run()
    values = mapping.cid2unichr
    if (
        not values
        or len(values) > 4096
        or not all(
            0 <= cid < 1 << (width * 8) and 1 <= len(value) <= 8
            for cid, value in values.items()
        )
    ):
        return None
    return dict(values)


# A valid Unicode character can itself be a spurious extraction label.
# Permit only the exact legacy label paired with a verified outline. Never
# infer a micro prefix from the letter m or from adjacent digits alone.
_PRESENTATION_LABELS = {
    "EuclidSymbol-Italic": {"α": "a", "δ": "d", "λ": "l", "μ": "m"},
    "EuclidSymbol": {"Δ": "D", "Φ": "F", "Σ": "S", "×": "´", "−": "-"},
}


def _lookup(face, program, cids, existing):
    if (
        not program
        or len(program) > 8_000_000
        or not program.startswith(b"\x00\x01\x00\x00")
    ):
        return {}
    with TTFont(BytesIO(program), lazy=True) as font:
        known = _OUTLINES.get((face, font["head"].unitsPerEm))
        if not known:
            return {}
        loc = font["loca"].locations
        data = font.getTableData("glyf")
    blank = _BLANKS.get(hashlib.sha256(program).hexdigest())
    # The composite Calibri 'ti' has no stand-alone outline. Verify
    # the placement instructions and BOTH component outlines together.
    ligature = (
        face == "Calibri"
        and len(loc) > 550
        and all(
            hashlib.sha256(data[loc[i] : loc[i + 1]]).hexdigest()[:24] == digest
            for i, digest in [
                (415, "0eedfdce18e199c0bb4a4835"),
                (424, "d41e72179e6c7f775001d622"),
                (549, "8a7de47c1af1a0d72a7c617a"),
            ]
        )
    )
    result = {}
    aliases = _PRESENTATION_LABELS.get(face, {})
    limit = min(len(cids), len(loc) - 1) if isinstance(cids, range) else len(cids)
    for cid in range(limit):
        prior = existing.get(cid, "")
        protected = prior and not (
            prior == "\ufffd" or len(prior) == 1 and 0xE000 <= ord(prior) <= 0xF8FF
        )
        if protected and prior not in aliases.values():
            continue
        gid = cids[cid]
        if not 0 < gid < len(loc) - 1:
            continue
        a, z = loc[gid : gid + 2]
        if ligature and gid == 415:
            result[cid] = "ti"
        elif a == z and gid == blank:
            result[cid] = " "
        elif 0 <= a < z <= len(data) and z - a <= 65536:
            digest = hashlib.sha256(data[a:z]).hexdigest()[:24]
            if digest in known and (
                not protected or aliases.get(known[digest]) == prior
            ):
                result[cid] = known[digest]
    return result


def _complete_math_surrogates(program, original, cids):
    """Fill a missing UTF-16 low surrogate from the embedded font's cmap.

    Some exporters put just D835 in a bfchar destination. Resolve the
    source glyph through the document's CID mapping and require a single
    matching mathematical code point in the selected collection face.
    """
    if (
        not original
        or len(original) > 32768
        or not program
        or not program.startswith(b"ttcf")
        or len(program) > 12_000_000
        or original.count(b"beginbfchar") != 1
        or original.count(b"endbfchar") != 1
        or b"bfrange" in original
        or b"usecmap" in original
    ):
        return None
    pre, _, body = original.partition(b"beginbfchar")
    content, _, post = body.partition(b"endbfchar")
    entry = re.compile(rb"(<([a-fA-F0-9]{4})>\s*)<([a-fA-F0-9]{4}(?:[a-fA-F0-9]{4})?)>")
    if entry.sub(b"", content).strip() or b"<D835>" not in content.upper():
        return None
    inverse = {}
    with TTFont(BytesIO(program), fontNumber=1, lazy=True) as font:
        if font["name"].getDebugName(6) != "CambriaMath":
            return None
        for value, name in (font.getBestCmap() or {}).items():
            if 0x1D400 <= value <= 0x1D7FF:
                inverse.setdefault(font.getGlyphID(name), set()).add(value)

    def replace(m):
        code = int(m[2], 16)
        if code >= len(cids) or m[3].upper() != b"D835":
            return m[0]
        options = inverse.get(cids[code], set())
        if len(options) != 1:
            return m[0]
        utf = chr(next(iter(options))).encode("utf-16-be").hex().upper().encode("ascii")
        return m[1] + b"<" + utf + b">" if utf.startswith(b"D835") else m[0]

    updated = entry.sub(replace, content)
    if updated == content:
        return None
    return pre + b"beginbfchar" + updated + b"endbfchar" + post


def _updated_map(document, xref, face, *, changes_only=False):
    width = _encoding(document, xref)
    if not width:
        return None
    cids = _cid_map(document, xref, width)
    if cids is None:
        return None
    kind, ref = document.xref_get_key(xref, "ToUnicode")
    if kind == "null" and face == "ArialMT" and width == 2:
        original = {}
    elif kind == "xref":
        data = _stream(document, ref)
        if width == 2 and face == "CambriaMath" and data and b"<D835>" in data.upper():
            if changes_only:
                return None
            return _complete_math_surrogates(
                document.extract_font(xref)[-1], data, cids
            )
        original = _existing(data, width)
        if original is None:
            return None
    else:
        return None
    extra = _lookup(face, document.extract_font(xref)[-1], cids, original)
    if not extra:
        return None
    if changes_only:
        return extra
    table = original | extra
    entries = [
        f"<{cid:0{2*width}X}> <{value.encode('utf-16-be').hex().upper()}>"
        for cid, value in sorted(table.items())
    ]
    blocks = []
    for index in range(0, len(entries), 100):
        portion = entries[index : index + 100]
        blocks.extend([f"{len(portion)} beginbfchar", *portion, "endbfchar"])
    return (
        "/CIDInit /ProcSet findresource begin\n12 dict begin begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /MatchedSymbols-UCS def /CMapType 2 def\n"
        f"1 begincodespacerange <{'00'*width}> <{'FF'*width}> endcodespacerange\n"
        + "\n".join(blocks)
        + "\nendcmap CMapName currentdict /CMap defineresource pop end end"
    ).encode("ascii")


def verified_ttf_map(document, xref, name, *, changes_only=False):
    """Return a repaired CMap, or only independently certified glyphs for context."""
    face = re.sub(r"\d+$", "", name.split("+")[-1])
    if not any(key[0] == face for key in _OUTLINES):
        return
    try:
        return _updated_map(document, xref, face, changes_only=changes_only)
    except (
        ValueError,
        IndexError,
        AttributeError,
        KeyError,
        RuntimeError,
        OverflowError,
        TypeError,
        TTLibError,
        AssertionError,
        EOFError,
    ):
        return


def restore_verified_ttf(document, xref, name):
    """Repair verified Unicode destinations, leaving artwork intact."""
    new = verified_ttf_map(document, xref, name)
    if new:
        target = document.get_new_xref()
        document.update_object(target, "<<>>")
        document.update_stream(target, new)
        document.xref_set_key(xref, "ToUnicode", f"{target} 0 R")
