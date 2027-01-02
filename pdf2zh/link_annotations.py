"""Keep link actions without displaying source-layout borders after reflow."""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
import re

from pdfminer.pdfdocument import PDFDestinationNotFound, PDFDocument
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import PDFObjRef, PDFStream, dict_value, resolve1
from pdfminer.psparser import PSLiteral, literal_name
from pymupdf import (
    Document,
    LINK_GOTO,
    LINK_GOTOR,
    LINK_LAUNCH,
    LINK_NAMED,
    LINK_URI,
    PDF_ANNOT_LINK,
    Page,
    Rect,
    get_pdf_str,
)


def _page_links_with_xrefs(page):
    """Recover missing annotation IDs without pairing links by array position.

    MuPDF returns zero IDs for an entire page when one of its link
    annotations has no action. Match a unique hit rectangle and verify
    named destinations when possible. Ignore inert annotation rectangles.
    """
    links = page.get_links()
    if not any(not link.get("xref") for link in links):
        return links
    used = {link["xref"] for link in links if link.get("xref")}
    doc = page.parent
    candidates = {}
    for ref, kind, *_ in page.annot_xrefs():
        if not ref or kind != PDF_ANNOT_LINK or ref in used:
            continue
        dtype, target = doc.xref_get_key(ref, "Dest")
        if dtype == "null":
            action, value = doc.xref_get_key(ref, "A/S")
            if action == "null":
                continue
            if value == "/GoTo":
                dtype, target = doc.xref_get_key(ref, "A/D")
        t, raw = doc.xref_get_key(ref, "Rect")
        if t != "array" or len(raw) > 256:
            continue
        try:
            coords = [float(c) for c in raw.strip("[]").split()]
        except ValueError:
            continue
        if len(coords) != 4:
            continue
        rect = (
            Rect(coords).normalize() * page.transformation_matrix * page.rotation_matrix
        )
        candidates[ref] = (rect, target if dtype == "string" else None)
    result = []
    for link in links:
        if not link.get("xref"):
            refs = [
                ref
                for ref, (rect, dest) in candidates.items()
                if ref not in used
                and all(abs(a - b) < 0.02 for a, b in zip(rect, link["from"]))
                and (
                    dest is None
                    or not link.get("nameddest")
                    or link["nameddest"] == dest
                )
            ]
            if len(refs) == 1:
                link = {**link, "xref": refs[0]}
                used.add(refs[0])
        result.append(link)
    return result


def _resolved_named_view(source, name, destinations):
    """Use a source-resolved named view for indirect name-tree limits."""
    if not name:
        return None
    value = destinations.get(name) or {}
    page = value.get("page", -1)
    view = value.get("dest", "")
    if (
        not isinstance(page, int)
        or not 0 <= page < len(source)
        or not isinstance(view, str)
    ):
        return None
    words = view.split()
    arities = {
        "/Fit": 0,
        "/FitB": 0,
        "/FitR": 4,
        "/XYZ": 3,
        "/FitH": 1,
        "/FitV": 1,
        "/FitBH": 1,
        "/FitBV": 1,
    }
    if not words or len(words) - 1 != arities.get(words[0]):
        return None
    if not all(
        re.fullmatch(r"null|[+-]?(?:\d+(?:\.\d*)?|\.\d+)", s) for s in words[1:]
    ):
        return None
    return source.page_xref(page), " ".join(words)


def _copy_pdf_value(value, parsed, source, destination, copied_refs) -> str:
    """Copy action operands without decoding URI bytes or retaining source xrefs."""
    if isinstance(value, PDFObjRef):
        if value.objid not in copied_refs:
            new_xref = destination.get_new_xref()
            copied_refs[value.objid] = new_xref
            resolved = parsed.getobj(value.objid)
            attributes = resolved.attrs if isinstance(resolved, PDFStream) else resolved
            destination.update_object(
                new_xref,
                _copy_pdf_value(attributes, parsed, source, destination, copied_refs),
            )
            if isinstance(resolved, PDFStream):
                destination.update_stream(new_xref, source.xref_stream(value.objid))
        return f"{copied_refs[value.objid]} 0 R"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return format(Decimal(str(value)), "f")
    if isinstance(value, bytes):
        return f"<{value.hex()}>"
    if isinstance(value, PSLiteral):
        name = literal_name(value).encode("utf-8")
        return "/" + "".join(
            (
                chr(byte)
                if 33 <= byte <= 126 and chr(byte) not in "#%()/<>[]{}"
                else f"#{byte:02X}"
            )
            for byte in name
        )
    if isinstance(value, list):
        return (
            "["
            + " ".join(
                _copy_pdf_value(item, parsed, source, destination, copied_refs)
                for item in value
            )
            + "]"
        )
    if isinstance(value, dict):
        return (
            "<<"
            + " ".join(
                _copy_pdf_value(
                    PSLiteral(key), parsed, source, destination, copied_refs
                )
                + " "
                + _copy_pdf_value(item, parsed, source, destination, copied_refs)
                for key, item in value.items()
            )
            + ">>"
        )
    raise ValueError(f"unsupported PDF link action operand: {type(value).__name__}")


def restore_imported_transparency_groups(
    source: Document, destination: Document, *, start_at: int
) -> None:
    """Keep page-level blending color spaces when assembling a bilingual PDF.

    MuPDF's page import does not retain /Group. Dropping a CMYK transparency
    group changes compositing and text antialiasing even with identical page
    operators and font programs. Copy referenced color-space/ICC objects too;
    source xref numbers cannot be reused in the destination document.
    """
    if start_at < 0 or start_at + len(source) > len(destination):
        raise ValueError("imported page range is outside the destination document")
    parsed = None
    copied_refs = {}
    for page_number, page in enumerate(source):
        if source.xref_get_key(page.xref, "Group")[0] == "null":
            continue
        if parsed is None:
            parsed = PDFDocument(PDFParser(BytesIO(source.tobytes(no_new_id=True))))
        group = dict_value(parsed.getobj(page.xref)).get("Group")
        # A producer can leave /CS pointing at a free xref. PDF readers
        # interpret that reference as null. Do not allocate a dangling
        # destination object or discard the other blending parameters.
        attributes = resolve1(group)
        if isinstance(attributes, dict):
            color = attributes.get("CS")
            if isinstance(color, PDFObjRef) and resolve1(color) is None:
                try:
                    absent = color.objid >= source.xref_length() or source.xref_object(
                        color.objid
                    ).strip() in {"", "null"}
                except RuntimeError as exc:
                    if "cannot find object in xref" not in str(exc):
                        raise
                    absent = True
                if absent:
                    group = {k: v for k, v in attributes.items() if k != "CS"}
        destination.xref_set_key(
            destination.page_xref(start_at + page_number),
            "Group",
            _copy_pdf_value(group, parsed, source, destination, copied_refs),
        )


def restore_imported_uri_links(
    source: Document, destination: Document, *, start_at: int
) -> None:
    """Preserve URI actions that MuPDF recreates as Launch/file actions.

    Relative URIs are reported as file links by get_links(), even when their
    actual PDF action is URI. Read the action dictionary to distinguish them
    from genuine file actions; do not resolve URLs or invent a base address.
    """
    if start_at < 0 or start_at + len(source) > len(destination):
        raise ValueError("imported page range is outside the destination document")
    parsed = None
    parsed_destination = None
    copied_refs = {
        source.page_xref(index): destination.page_xref(start_at + index)
        for index in range(len(source))
    }
    for page_number, source_page in enumerate(source):
        copied_page = destination[start_at + page_number]
        source_links = [
            link for link in _page_links_with_xrefs(source_page) if link.get("xref")
        ]
        if not any(
            source.xref_get_key(link["xref"], "A/S")[1] == "/URI"
            for link in source_links
        ):
            continue
        if parsed is None:
            parsed = PDFDocument(PDFParser(BytesIO(source.tobytes())))
            parsed_destination = PDFDocument(PDFParser(BytesIO(destination.tobytes())))
        existing = [
            link
            for link in _page_links_with_xrefs(copied_page)
            if link.get("xref")
            and destination.xref_get_key(link["xref"], "A/S")[1]
            in ("/URI", "/Launch", "/GoToR")
        ]
        for link in source_links:
            action_kind = source.xref_get_key(link["xref"], "A/S")[1]
            if action_kind not in ("/URI", "/Launch", "/GoToR"):
                continue
            original = dict_value(parsed.getobj(link["xref"]))
            original_rect = resolve1(original["Rect"])
            # Older MuPDF imports rotated link coordinates as though they were
            # unrotated. Accept that imported rectangle as well as the original
            # PDF rectangle, then restore the original geometry below.
            imported_rect = link["from"] * ~source_page.transformation_matrix
            imported_action = {
                LINK_URI: "/URI",
                LINK_LAUNCH: "/Launch",
                LINK_GOTOR: "/GoToR",
            }.get(link["kind"])
            matching = None
            for old in existing:
                if destination.xref_get_key(old["xref"], "A/S")[1] not in (
                    action_kind,
                    imported_action,
                ):
                    continue
                old_annotation = dict_value(parsed_destination.getobj(old["xref"]))
                rect = resolve1(old_annotation["Rect"])
                if any(
                    all(abs(left - right) < 0.01 for left, right in zip(rect, expected))
                    for expected in (original_rect, imported_rect)
                ):
                    matching = old
                    break
            if matching is not None:
                # Consume genuine Launch links as well: overlapping links must
                # remain paired with their corresponding annotation in order.
                existing.remove(matching)
            if action_kind != "/URI":
                continue
            if matching is None:
                previous_xrefs = {xref for xref, *_ in copied_page.annot_xrefs()}
                copied_page.insert_link(
                    {"kind": LINK_URI, "from": link["from"], "uri": "about:blank"}
                )
                new_xref = next(
                    xref
                    for xref, *_ in copied_page.annot_xrefs()
                    if xref not in previous_xrefs
                )
            else:
                new_xref = matching["xref"]
            for key in ("A", "Rect", "QuadPoints"):
                if key in original:
                    destination.xref_set_key(
                        new_xref,
                        key,
                        _copy_pdf_value(
                            original[key], parsed, source, destination, copied_refs
                        ),
                    )


def _internal_destination(document: PDFDocument, xref: int):
    """Read destination operands without normalizing coordinates or nulls."""
    annotation = dict_value(document.getobj(xref))
    target = resolve1(annotation.get("Dest"))
    if target is None:
        action = dict_value(annotation.get("A", {}))
        if literal_name(action.get("S")) != "GoTo":
            return None
        target = resolve1(action.get("D"))
    if isinstance(target, PSLiteral):
        target = literal_name(target)
    if isinstance(target, (str, bytes)):
        try:
            target = resolve1(document.get_dest(target))
        except (KeyError, TypeError, PDFDestinationNotFound):
            alternate = (
                target.decode("latin-1")
                if isinstance(target, bytes)
                else target.encode("utf-8")
            )
            try:
                target = resolve1(document.get_dest(alternate))
            except (KeyError, TypeError, PDFDestinationNotFound):
                return None
    if isinstance(target, dict):
        target = resolve1(target.get("D"))
    if not isinstance(target, list) or len(target) < 2:
        return None
    page, view, *operands = target
    if not isinstance(page, PDFObjRef) or not isinstance(view, PSLiteral):
        return None
    if literal_name(view) not in (
        "XYZ",
        "Fit",
        "FitH",
        "FitV",
        "FitR",
        "FitB",
        "FitBH",
        "FitBV",
    ):
        return None
    operands = [resolve1(value) for value in operands]
    if any(
        value is not None and not isinstance(value, (int, float)) for value in operands
    ):
        return None
    tail = " ".join("null" if value is None else str(value) for value in operands)
    return page.objid, f"/{literal_name(view)} {tail}".rstrip()


def restore_imported_named_links(
    source: Document, destination: Document, *, start_at: int
) -> None:
    """Restore named internal links omitted when MuPDF imports PDF pages.

    The imported pages do not bring their document-level destination name tree.
    Resolve names in the source and use explicit page references in the copy.
    Doing this before interleaving pages lets PDF page references follow their
    corresponding translated pages, including forward and backward targets.
    """
    if start_at < 0 or start_at + len(source) > len(destination):
        raise ValueError("imported page range is outside the destination document")
    parsed = None
    page_numbers = {source.page_xref(index): index for index in range(len(source))}
    names = None
    for page_number, source_page in enumerate(source):
        copied_page = destination[start_at + page_number]
        existing = [
            old for old in _page_links_with_xrefs(copied_page) if old.get("xref")
        ]
        for link in _page_links_with_xrefs(source_page):
            if link["kind"] != LINK_NAMED:
                continue
            if parsed is None:
                parsed = PDFDocument(PDFParser(BytesIO(source.tobytes())))
            # A live MuPDF page can cache the pre-translation hit rectangle.
            # The serialized annotation is authoritative after a reflow. Use
            # the same page transform as the importer for unrotated pages.
            if link.get("xref") and not source_page.rotation:
                annotation = dict_value(parsed.getobj(link["xref"]))
                raw = resolve1(annotation.get("Rect"))
                if (
                    isinstance(raw, (list, tuple))
                    and len(raw) == 4
                    and all(isinstance(v, (int, float)) for v in raw)
                ):
                    actual = Rect(raw) * source_page.transformation_matrix
                    if not actual.is_empty and any(
                        abs(a - b) > 0.01 for a, b in zip(actual, link["from"])
                    ):
                        link = {**link, "from": actual}
            resolved = (
                _internal_destination(parsed, link["xref"])
                if link.get("xref")
                else None
            )
            if resolved is None and link.get("nameddest"):
                if names is None:
                    names = source.resolve_names()
                resolved = _resolved_named_view(source, link["nameddest"], names)
            if resolved is None or resolved[0] not in page_numbers:
                # Some source PDFs contain names with no destination. Retain
                # those references without guessing a page for a broken link.
                name = link.get("nameddest")
                if not name:
                    continue
                imported_target = -1
                explicit_destination = get_pdf_str(name)
            else:
                target_page = page_numbers[resolved[0]]
                imported_target = start_at + target_page
                page_xref = destination.page_xref(imported_target)
                explicit_destination = f"[{page_xref} 0 R {resolved[1]}]"
            # Avoid duplicating links when called again or when a newer MuPDF
            # already imports a named destination as a resolved direct link.
            matching = next(
                (
                    old
                    for old in existing
                    if old["from"] == link["from"]
                    and (
                        (
                            old["kind"] == LINK_NAMED
                            and link.get("nameddest") is not None
                            and old.get("nameddest") == link.get("nameddest")
                        )
                        or (
                            "".join(
                                destination.xref_get_key(old["xref"], "A/D")[1].split()
                            )
                            == "".join(explicit_destination.split())
                        )
                    )
                ),
                None,
            )
            replacement = {
                "kind": LINK_GOTO,
                "from": link["from"],
                "page": imported_target,
            }
            if imported_target < 0:
                replacement["to"] = link["nameddest"]
            if matching is None:
                previous_xrefs = {xref for xref, *_ in copied_page.annot_xrefs()}
                copied_page.insert_link(replacement)
                new_xref = next(
                    xref
                    for xref, *_ in copied_page.annot_xrefs()
                    if xref not in previous_xrefs
                )
            else:
                existing.remove(matching)
                new_xref = matching["xref"]
                if matching["kind"] == LINK_NAMED:
                    copied_page.update_link(
                        {**replacement, "xref": new_xref, "id": matching.get("id", "")}
                    )
            # Named and direct link dictionaries expose different coordinate
            # conventions in MuPDF. Raw operands preserve view, zoom and nulls.
            destination.xref_set_key(new_xref, "A/D", explicit_destination)
            copied_page = destination.reload_page(copied_page)


def suppress_reflowed_link_borders(page: Page) -> None:
    """Hide standard link borders on a page whose text has been rebuilt.

    Source rectangles no longer describe the translated text. Keep the action,
    destination and hit area intact; this does not claim to relocate links.
    Walk annotation xrefs rather than resolved links so named destinations and
    unsupported action types are retained. Custom appearance streams are left
    alone because they may contain meaningful artwork, not just a border.
    """
    doc = page.parent
    for xref, *_ in page.annot_xrefs():
        if doc.xref_get_key(xref, "Subtype") != ("name", "/Link"):
            continue
        if doc.xref_get_key(xref, "AP")[0] != "null":
            continue
        doc.xref_set_key(xref, "Border", "[0 0 0]")
        # Replace locally: a shared indirect BS dictionary must not change
        # the appearance of annotations on untranslated pages.
        doc.xref_set_key(xref, "BS", "<< /W 0 >>")
