import logging
import math
from asyncio import CancelledError
from decimal import Decimal
from io import StringIO
from typing import Any, Dict, Optional, Sequence, cast
import numpy as np

from pdfminer import settings
from pdfminer.pdfcolor import PREDEFINED_COLORSPACE, PDFColorSpace
from pdfminer.pdfdevice import PDFDevice
from pdfminer.pdfinterp import (
    PDFPageInterpreter,
    PDFResourceManager,
    PDFContentParser,
    PDFInterpreterError,
    Color,
    PDFStackT,
    LITERAL_FORM,
    LITERAL_IMAGE,
)
from pdfminer.pdffont import PDFFont
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import (
    PDFObjRef,
    PDFStream,
    dict_value,
    list_value,
    resolve1,
    stream_value,
)
from pdfminer.psexceptions import PSEOF
from pdfminer.psparser import (
    PSKeyword,
    PSLiteral,
    keyword_name,
    literal_name,
)
from pdfminer.utils import (
    MATRIX_IDENTITY,
    Matrix,
    Rect,
    mult_matrix,
    apply_matrix_pt,
)

from pdf2zh.codex_errors import CodexExecutionError, CodexOutputError, CodexTimeoutError
from pdf2zh.formula_geometry import (
    angle_outline,
    division_fill,
    radical_outline,
    slanted_fill,
)
from pdf2zh.glyphs import math_text
from pdf2zh.source_font import (
    repair_embedded_cff_encoding,
    repair_letterlike_aliases,
    repair_stix_replacement_mapping,
)
from pdf2zh.translator import TranslationAbortedError
from pdf2zh.openai_access import OpenAIServiceError

log = logging.getLogger(__name__)

MAX_FORM_EXPANSION_DEPTH = 64
MAX_CONTENT_FILTER_LAYERS = 16


def safe_float(o: Any) -> Optional[float]:
    try:
        return float(o)
    except (TypeError, ValueError):
        return None


def _page_linewidth(ctm, start, end, linewidth):
    """Convert a stroke's width to the page-space normal of its direction."""
    a, b, c, d, _, _ = ctm
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    transformed_length = math.hypot(a * dx + c * dy, b * dx + d * dy)
    if length == 0 or transformed_length == 0:
        return float(linewidth)
    return float(linewidth) * abs(a * d - b * c) * length / transformed_length


def _matrix_operands(*values):
    """PDF real numbers have no exponent syntax. Retain tiny shear terms."""
    if len(values) != 6 or not all(math.isfinite(v) for v in values):
        raise PDFInterpreterError("Invalid PDF transformation matrix")
    return " ".join(format(Decimal(str(v)), "f") for v in values)


def _serialize_pdf_operand(value: Any) -> str:
    """Emit PDF arrays with PDF separators instead of Python list commas."""
    if isinstance(value, PSLiteral):
        encoded = "".join(
            (
                chr(byte)
                if 33 <= byte <= 126 and chr(byte) not in "()<>[]{}/%#"
                else f"#{byte:02X}"
            )
            for byte in literal_name(value).encode("utf-8")
        )
        return "/" + encoded
    if isinstance(value, (list, tuple)):
        return "[" + " ".join(_serialize_pdf_operand(item) for item in value) + "]"
    if isinstance(value, float):
        return f"{value:f}"
    return str(value).replace("'", "")


def _serialize_inline_image(image: PDFStream) -> str:
    """Keep inline image bytes in the retained graphics stream, safely as ASCII.

    Prefix ASCIIHexDecode to the original filter chain rather than re-encoding
    decoded pixels. This keeps predictor/JPEG/mask data and the current CTM and
    color state intact, while avoiding binary EI sequences in the patched PDF.
    """

    def operand(value):
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, bytes):
            return "<" + value.hex() + ">"
        if isinstance(value, PDFObjRef):
            return f"{value.objid} 0 R"
        if isinstance(value, dict):
            return (
                "<< "
                + " ".join(
                    _serialize_pdf_operand(PSLiteral(str(key))) + " " + operand(item)
                    for key, item in value.items()
                )
                + " >>"
            )
        if isinstance(value, (list, tuple)):
            return "[" + " ".join(operand(item) for item in value) + "]"
        return _serialize_pdf_operand(value)

    attributes = dict(image.attrs)
    data = image.rawdata
    filters = image.get_filters()
    if data is None:
        data = image.get_data()
        filters = []
    for key in ("F", "Filter", "DP", "DecodeParms", "FDecodeParms", "Length"):
        attributes.pop(key, None)
    attributes["F"] = [PSLiteral("ASCIIHexDecode")] + [item[0] for item in filters]
    if any(item[1] for item in filters):
        attributes["DP"] = [None] + [item[1] for item in filters]
    header = " ".join(
        _serialize_pdf_operand(PSLiteral(str(key))) + " " + operand(value)
        for key, value in attributes.items()
    )
    return "BI " + header + "\nID\n" + data.hex() + ">\nEI\n"


class PDFPageInterpreterEx(PDFPageInterpreter):
    """Processor for the content of a PDF page

    Reference: PDF Reference, Appendix A, Operator Summary
    """

    def __init__(
        self, rsrcmgr: PDFResourceManager, device: PDFDevice, obj_patch
    ) -> None:
        self.rsrcmgr = rsrcmgr
        self.device = device
        self.obj_patch = obj_patch
        self.form_path = ()

    def dup(self) -> "PDFPageInterpreterEx":
        return self.__class__(self.rsrcmgr, self.device, self.obj_patch)

    def get_current_state(self):
        # pdfminer saves color values but leaves the active color spaces out of
        # q/Q. Losing them changes how many SC(N)/sc(n) operands we consume,
        # corrupting subsequent source paths after a nested grayscale glyph.
        return (*super().get_current_state(), self.scs, self.ncs)

    def set_current_state(self, state):
        super().set_current_state(state[:3])
        self.scs, self.ncs = state[3:]

    def init_resources(self, resources: Dict[object, object]) -> None:
        # 重载设置 fontid 和 descent
        """Prepare the fonts and XObjects listed in the Resource attribute."""
        self.resources = resources
        self.fontmap: Dict[object, PDFFont] = {}
        self.fontid: Dict[PDFFont, object] = {}
        self.xobjmap = {}
        self.csmap: Dict[str, PDFColorSpace] = PREDEFINED_COLORSPACE.copy()
        if not resources:
            return

        def get_colorspace(spec: object) -> Optional[PDFColorSpace]:
            if isinstance(spec, list):
                name = literal_name(spec[0])
            else:
                name = literal_name(spec)
            if name == "ICCBased" and isinstance(spec, list) and len(spec) >= 2:
                return PDFColorSpace(name, stream_value(spec[1])["N"])
            elif name == "DeviceN" and isinstance(spec, list) and len(spec) >= 2:
                return PDFColorSpace(name, len(list_value(spec[1])))
            else:
                return PREDEFINED_COLORSPACE.get(name)

        for k, v in dict_value(resources).items():
            # log.debug("Resource: %r: %r", k, v)
            if k == "Font":
                for fontid, spec in dict_value(v).items():
                    objid = None
                    if isinstance(spec, PDFObjRef):
                        objid = spec.objid
                    spec = dict_value(spec)
                    self.fontmap[fontid] = self.rsrcmgr.get_font(objid, spec)
                    repair_embedded_cff_encoding(self.fontmap[fontid], spec)
                    repair_letterlike_aliases(self.fontmap[fontid], spec)
                    repair_stix_replacement_mapping(self.fontmap[fontid], spec)
                    verified = getattr(self.device, "verified_math_codes", {}).get(
                        objid
                    )
                    if verified:
                        self.fontmap[fontid]._pdf2zh_verified_codes = verified
                    self.fontmap[fontid].descent = 0  # hack fix descent
                    self.fontid[self.fontmap[fontid]] = fontid
            elif k == "ColorSpace":
                for csid, spec in dict_value(v).items():
                    colorspace = get_colorspace(resolve1(spec))
                    if colorspace is not None:
                        if colorspace.name in ("ICCBased", "DeviceN"):
                            # Keep the original resource and profile for source
                            # glyphs; converting its components to RGB changes
                            # colors when the profile is not device RGB.
                            colorspace._pdf2zh_resource_name = csid
                        self.csmap[csid] = colorspace
            elif k == "ProcSet":
                self.rsrcmgr.get_procset(list_value(v))
            elif k == "XObject":
                for xobjid, xobjstrm in dict_value(v).items():
                    self.xobjmap[xobjid] = xobjstrm
        # Figures are finalized while page contents are still being interpreted.
        # Publish the current page's resource maps immediately so both immediate
        # figure rendering and deferred page rendering use the correct fonts.
        self.device.fontid = self.fontid
        self.device.fontmap = self.fontmap

    def do_S(self) -> None:
        # 重载过滤非公式线条
        """Stroke path"""

        def is_black(color: Color) -> bool:
            if color is None:
                # PDF's initial stroke color is black; pdfminer represents an
                # untouched default as None. Publisher fractions often rely on it.
                return self.scs is None or self.scs.name == "DeviceGray"
            if isinstance(color, (tuple, list)):
                if len(color) == 4:
                    # The all-zero CMYK color is white, not a formula rule.
                    return tuple(color) == (0, 0, 0, 1)
                return bool(color) and all(component == 0 for component in color)
            else:
                return color == 0

        self._pending_uri_underline_marker = ""
        preserve = getattr(self.device, "preserve_source_stroke", None)
        if (
            callable(preserve)
            and len(self.curpath) == 2
            and self.curpath[0][0] == "m"
            and self.curpath[1][0] == "l"
            and preserve(
                apply_matrix_pt(self.ctm, self.curpath[0][-2:]),
                apply_matrix_pt(self.ctm, self.curpath[1][-2:]),
            )
        ):
            self.curpath = []
            return
        marker = getattr(self.device, "mark_uri_underline", None)
        if (
            callable(marker)
            and len(self.curpath) == 2
            and self.curpath[0][0] == "m"
            and self.curpath[1][0] == "l"
        ):
            self._pending_uri_underline_marker = marker(
                apply_matrix_pt(self.ctm, self.curpath[0][-2:]),
                apply_matrix_pt(self.ctm, self.curpath[1][-2:]),
                self.graphicstate,
            )
            if self._pending_uri_underline_marker:
                self.curpath = []
                return

        if (
            len(self.curpath) == 2
            and self.curpath[0][0] == "m"
            and self.curpath[1][0] == "l"
            and apply_matrix_pt(self.ctm, self.curpath[0][-2:])[1]
            == apply_matrix_pt(self.ctm, self.curpath[1][-2:])[1]
            and is_black(self.graphicstate.scolor)
            # Dashed diagram lines must stay in the original graphics stream;
            # the movable formula-line renderer only represents solid rules.
            and not (self.graphicstate.dash and self.graphicstate.dash[0])
        ):  # 独立直线，水平，黑色
            # print(apply_matrix_pt(self.ctm,self.curpath[0][-2:]),apply_matrix_pt(self.ctm,self.curpath[1][-2:]),self.graphicstate.scolor)
            # pdfminer transforms the path points but leaves linewidth in user
            # space. Our later renderer has an identity CTM, so it needs the
            # perpendicular page-space width as well (including anisotropy).
            state = self.graphicstate.copy()
            state.linewidth = _page_linewidth(
                self.ctm,
                self.curpath[0][-2:],
                self.curpath[1][-2:],
                state.linewidth,
            )
            self.device.paint_path(state, True, False, False, self.curpath)
            self.curpath = []
            return "n"
        else:
            self.curpath = []

    ############################################################
    # 重载过滤非公式线条（F/B）
    def do_f(self) -> None:
        """Fill path using nonzero winding number rule"""
        # self.device.paint_path(self.graphicstate, False, True, False, self.curpath)
        self._pending_filled_rule_marker = ""
        self._pending_uri_underline_marker = ""
        self._record_filled_horizontal_rule()
        # Some publishers paint a zero-height, two-point filled line under
        # each hyperlink. Require an exact link match before marking it.
        underline = getattr(self.device, "mark_uri_underline", None)
        if (
            callable(underline)
            and (
                len(self.curpath) == 2
                or len(self.curpath) == 3
                and self.curpath[-1][0] == "h"
            )
            and self.curpath[0][0] == "m"
            and self.curpath[1][0] == "l"
        ):
            self._pending_uri_underline_marker = underline(
                apply_matrix_pt(self.ctm, self.curpath[0][-2:]),
                apply_matrix_pt(self.ctm, self.curpath[1][-2:]),
                self.graphicstate,
                filled=True,
            )
        self._pending_orcid_badge_marker = ""
        marker = getattr(self.device, "mark_orcid_badge_path", None)
        if callable(marker):
            points = [
                apply_matrix_pt(self.ctm, item[i : i + 2])
                for item in self.curpath
                for i in range(1, len(item) - 1, 2)
            ]
            if points:
                self._pending_orcid_badge_marker = marker(
                    (
                        min(p[0] for p in points),
                        min(p[1] for p in points),
                        max(p[0] for p in points),
                        max(p[1] for p in points),
                    )
                )
        self.curpath = []

    def _record_filled_horizontal_rule(self):
        """Identify printed URI underlines, otherwise record black rule candidates."""
        color = self.graphicstate.ncolor
        black = color in (None, 0) or (
            isinstance(color, (tuple, list))
            and (
                tuple(color) == (0, 0, 0, 1) or len(color) in (1, 3) and not any(color)
            )
        )
        # Some journals use a dark ICC ink even for ordinary black type.
        # Keep this limited to near-neutral three-component fills. A rule
        # still requires complete matching numerator/denominator geometry.
        neutral_ink = (
            isinstance(color, (tuple, list))
            and len(color) == 3
            and all(isinstance(v, (int, float)) and 0 <= v <= 0.20 for v in color)
            and max(color) - min(color) <= 0.035
            and getattr(getattr(self, "ncs", None), "name", None)
            in {"ICCBased", "DeviceRGB"}
        )
        if not (black or neutral_ink) and not getattr(
            self.device, "printed_address_rows", None
        ):
            return
        if (
            len(self.curpath) not in (4, 5, 6, 7, 8, 11, 12, 13)
            or self.curpath[0][0] != "m"
            or any(item[0] not in {"m", "l", "h"} for item in self.curpath)
            or sum(item[0] == "m" for item in self.curpath) != 1
        ):
            return
        points = [
            apply_matrix_pt(self.ctm, item[-2:])
            for item in self.curpath
            if item[0] in {"m", "l"}
        ]
        if len(points) in (5, 7, 12) and all(
            abs(a - b) <= 1e-6 for a, b in zip(points[0], points[-1])
        ):
            points.pop()
        if black and len(points) == 6 and angle_outline(points):
            item = getattr(self.device, "cur_item", None)
            remember = getattr(self.device, "mark_angle_outline", None)
            if item is not None and callable(remember):
                self._pending_filled_rule_marker = remember(item, tuple(points))
            return
        if black and len(points) == 11 and radical_outline(points):
            item = getattr(self.device, "cur_item", None)
            remember = getattr(self.device, "mark_root_outline", None)
            if item is not None and callable(remember):
                self._pending_filled_rule_marker = remember(item, tuple(points))
            return
        if len(points) != 4:
            return
        x0, y0 = min(p[0] for p in points), min(p[1] for p in points)
        x1, y1 = max(p[0] for p in points), max(p[1] for p in points)
        if black and division_fill(points):
            item = getattr(self.device, "cur_item", None)
            remember = getattr(self.device, "mark_division_fill", None)
            if item is not None and callable(remember):
                self._pending_filled_rule_marker = remember(item, tuple(points))
            return
        if black and slanted_fill(points):
            item = getattr(self.device, "cur_item", None)
            remember = getattr(self.device, "mark_sloped_fill", None)
            if item is not None and callable(remember):
                self._pending_filled_rule_marker = remember(item, tuple(points))
            return
        vertical = (
            (black or neutral_ink)
            and 3 <= y1 - y0 <= 26
            and 0.018 * (y1 - y0) <= x1 - x0 <= 0.16 * (y1 - y0)
        )
        if not vertical and not (
            0.05 <= y1 - y0 <= 2 and x1 - x0 >= max(1.8, 4 * (y1 - y0))
        ):
            return
        if any(
            abs(p[0] - q[0]) > 1e-6 and abs(p[1] - q[1]) > 1e-6
            for p, q in zip(points, points[1:] + points[:1])
        ):
            return
        if len({(round(x, 6), round(y, 6)) for x, y in points}) != 4:
            return
        if vertical:
            item = getattr(self.device, "cur_item", None)
            remember = getattr(self.device, "mark_filled_rule", None)
            if item is not None and callable(remember):
                self._pending_filled_rule_marker = remember(item, (x0, y0, x1, y1))
            return
        if x1 - x0 < 2.75:
            # Small caption accents need a separate track. They are too
            # short to promote to fraction bars, table rules or link lines.
            item = getattr(self.device, "cur_item", None)
            remember = getattr(self.device, "mark_short_accent", None)
            if item is not None and black and callable(remember):
                self._pending_filled_rule_marker = remember(item, (x0, y0, x1, y1))
            return
        underline = getattr(self.device, "mark_printed_address_rule", None)
        if callable(underline):
            self._pending_uri_underline_marker = underline((x0, y0, x1, y1))
            if self._pending_uri_underline_marker:
                return
        if not (black or neutral_ink):
            return
        item = getattr(self.device, "cur_item", None)
        if item is not None:
            if black:
                if not hasattr(item, "_pdf2zh_filled_rules"):
                    item._pdf2zh_filled_rules = []
                item._pdf2zh_filled_rules.append((x0, y0, x1, y1))
            remember = getattr(self.device, "mark_filled_rule", None)
            if callable(remember) and x1 - x0 <= 65 and y1 - y0 <= 1.2:
                self._pending_filled_rule_marker = remember(item, (x0, y0, x1, y1))

    def do_F(self) -> None:
        """Fill path using nonzero winding number rule (obsolete)"""
        self.do_f()

    def do_f_a(self) -> None:
        """Fill path using even-odd rule"""
        # self.device.paint_path(self.graphicstate, False, True, True, self.curpath)
        self.do_f()

    def do_B(self) -> None:
        """Fill and stroke path using nonzero winding number rule"""
        # self.device.paint_path(self.graphicstate, True, True, False, self.curpath)
        self.curpath = []

    def do_B_a(self) -> None:
        """Fill and stroke path using even-odd rule"""
        # self.device.paint_path(self.graphicstate, True, True, True, self.curpath)
        self.curpath = []

    ############################################################
    # 重载返回调用参数（SCN）
    def do_SCN(self) -> None:
        """Set color for stroking operations."""
        if self.scs:
            n = self.scs.ncomponents
        else:
            if settings.STRICT:
                raise PDFInterpreterError("No colorspace specified!")
            n = 1
        args = self.pop(n)
        self.graphicstate.scolor = cast(Color, args)
        return args

    def do_scn(self) -> None:
        """Set color for nonstroking operations"""
        if self.ncs:
            n = self.ncs.ncomponents
        else:
            if settings.STRICT:
                raise PDFInterpreterError("No colorspace specified!")
            n = 1
        args = self.pop(n)
        self.graphicstate.ncolor = cast(Color, args)
        return args

    def do_SC(self) -> None:
        """Set color for stroking operations"""
        return self.do_SCN()

    def do_sc(self) -> None:
        """Set color for nonstroking operations"""
        return self.do_scn()

    def do_Do(self, xobjid_arg: PDFStackT) -> str | None:
        # 重载设置 xobj 的 obj_patch
        """Invoke named XObject"""
        xobjid = literal_name(xobjid_arg)
        try:
            xobj = stream_value(self.xobjmap[xobjid])
        except KeyError:
            if settings.STRICT:
                raise PDFInterpreterError("Undefined xobject id: %r" % xobjid)
            return
        # log.debug("Processing xobj: %r", xobj)
        subtype = xobj.get("Subtype")
        if subtype is LITERAL_FORM and "BBox" in xobj:
            # Match BabelDOC 0.7's active Form expansion depth limit. Sibling
            # invocations are independent and can legitimately reuse a Form.
            ref = getattr(xobj, "objid", None) or id(xobj)
            if ref in self.form_path:
                raise PDFInterpreterError("PDF Form XObject 引用成环，已停止解析。")
            if len(self.form_path) >= MAX_FORM_EXPANSION_DEPTH:
                raise PDFInterpreterError(
                    f"PDF Form XObject 嵌套超过 {MAX_FORM_EXPANSION_DEPTH} 层，已停止解析。"
                )
            interpreter = self.dup()
            interpreter.form_path = (*self.form_path, ref)
            bbox = cast(Rect, list_value(xobj["BBox"]))
            matrix = cast(Matrix, list_value(xobj.get("Matrix", MATRIX_IDENTITY)))
            # According to PDF reference 1.7 section 4.9.1, XObjects in
            # earlier PDFs (prior to v1.2) use the page's Resources entry
            # instead of having their own Resources entry.
            xobjres = xobj.get("Resources")
            if xobjres:
                resources = dict_value(xobjres)
            else:
                resources = self.resources.copy()
            self.device.begin_figure(xobjid, bbox, matrix)
            ctm = mult_matrix(matrix, self.ctm)
            ops_base = interpreter.render_contents(
                resources,
                [xobj],
                ctm=ctm,
                initial_state=self.get_current_state(),
            )
            # Form invocation implicitly saves and restores the caller's
            # graphics state. Its final color spaces must not leak outward.
            try:  # 有的时候 form 字体加不上这里会烂掉
                self.device.fontid = interpreter.fontid
                self.device.fontmap = interpreter.fontmap
                ops_new = self.device.end_figure(xobjid)
                ctm_inv = np.linalg.inv(np.array(ctm[:4]).reshape(2, 2))
                pos_inv = -np.asarray(ctm[4:]) @ ctm_inv
                inverse = _matrix_operands(
                    *ctm_inv.flatten().tolist(), *pos_inv.tolist()
                )
                self.obj_patch[self.xobjmap[xobjid].objid] = (
                    f"q {ops_base}Q {inverse} cm {ops_new}"
                )
            except (
                CancelledError,
                TranslationAbortedError,
                OpenAIServiceError,
                CodexExecutionError,
                CodexOutputError,
                CodexTimeoutError,
            ):
                # end_figure translates text inside Form XObjects, including
                # journal mastheads. A pending browser request must stop the
                # page here, before later regions can hide the original error
                # behind TASK_PENDING_BATCH or produce an incomplete page.
                raise
            except Exception:
                pass
        elif subtype is LITERAL_IMAGE and "Width" in xobj and "Height" in xobj:
            if self._extract_fraction_image_rule(xobj):
                return "n"
            self.device.begin_figure(xobjid, (0, 0, 1, 1), MATRIX_IDENTITY)
            self.device.render_image(xobjid, xobj)
            self.device.end_figure(xobjid)
            track = getattr(self.device, "mark_inline_stencil", None)
            if not self.form_path and track and xobj.get("ImageMask"):
                return track(xobjid, xobj, self.ctm, self.graphicstate.ncolor)
        else:
            # unsupported xobject type.
            pass

    def _extract_fraction_image_rule(self, xobj, *, inline=False) -> bool:
        """Move a solid one-pixel stencil fraction rule with nearby mathematics."""
        if not (
            xobj.get("ImageMask", xobj.get("IM"))
            and xobj.get("Width", xobj.get("W"))
            == xobj.get("Height", xobj.get("H"))
            == 1
            and xobj.get("BitsPerComponent", xobj.get("BPC", 1)) == 1
        ):
            return False
        a, b, c, d, _, _ = self.ctm
        width, height = abs(a), abs(d)
        if (
            abs(b) > 1e-6
            or abs(c) > 1e-6
            or not (1 <= width <= 80 and 0.05 <= height <= 1 and width >= 4 * height)
        ):
            return False
        color = self.graphicstate.ncolor
        if color not in (None, 0) and not (
            isinstance(color, (list, tuple))
            and (
                tuple(color) == (0, 0, 0, 1) or len(color) in (1, 3) and not any(color)
            )
        ):
            return False
        if inline:
            # Leave arbitrary binary artwork untouched. The unfiltered
            # stencil can be a fraction bar beneath a numerator, or
            # the roof meeting the raised tip of an actual radical.
            if xobj.get_filters():
                return False
            previous = getattr(getattr(self.device, "cur_item", None), "_objs", ())
            if not previous or not hasattr(previous[-1], "fontname"):
                return False
            last = previous[-1]
            x, y = apply_matrix_pt(self.ctm, (0, 0.5))
            numerator = (
                min(x, x + a) - 0.1 <= (last.x0 + last.x1) / 2 <= max(x, x + a) + 0.1
                and 0 < last.y0 - y < last.size
            )
            roof = (
                math_text(last) == "√"
                and abs(last.matrix[1]) + abs(last.matrix[2]) < 0.01
                and 0.32 * last.size < width < 6.4 * last.size
                and height < 0.10 * last.size
                and abs(min(x, x + a) - last.x1) < 0.08 * last.size
                and abs(y - last.y0) < 0.10 * last.size
            )
            if not (numerator or roof):
                return False
            data = xobj.rawdata
        else:
            data = xobj.get_data()
        decode = list_value(xobj.get("Decode", xobj.get("D", [0, 1])))
        if not data or decode not in ([0, 1], [1, 0]):
            return False
        if bool(data[0] & 128) != (decode == [1, 0]):
            return False
        start = apply_matrix_pt(self.ctm, (0, 0.5))
        end = apply_matrix_pt(self.ctm, (1, 0.5))
        layout = getattr(self.device, "layout", {}).get(self.device.cur_item.pageid)
        if layout is None:
            return False
        h, w = layout.shape
        if any(
            layout[int(np.clip(y, 0, h - 1)), int(np.clip(x, 0, w - 1))] <= 1
            for x, y in (start, end)
        ):
            return False
        state = self.graphicstate.copy()
        state.linewidth = height
        objects = getattr(self.device.cur_item, "_objs", ())
        count = len(objects)
        self.device.paint_path(
            state, True, False, False, [("m", 0, 0.5), ("l", 1, 0.5)]
        )
        if len(objects) == count + 1 and hasattr(objects[-1], "pts"):
            objects[-1]._pdf2zh_bitmap_rule = True
        return True

    def process_page(self, page: PDFPage) -> None:
        # 重载设置 page 的 obj_patch
        # log.debug("Processing page: %r", page)
        # print(page.mediabox,page.cropbox)
        # (x0, y0, x1, y1) = page.mediabox
        x0, y0, x1, y1 = page.cropbox
        if page.rotate == 90:
            ctm = (0, -1, 1, 0, -y0, x1)
        elif page.rotate == 180:
            ctm = (-1, 0, 0, -1, x1, y1)
        elif page.rotate == 270:
            ctm = (0, 1, -1, 0, y1, -x0)
        else:
            ctm = (1, 0, 0, 1, -x0, -y0)
        self.device.begin_page(page, ctm)
        ops_base = self.render_contents(page.resources, page.contents, ctm=ctm)
        self.device.fontid = self.fontid
        self.device.fontmap = self.fontmap
        ops_result = self.device.end_page(page)
        deferred_ops = ops_result if isinstance(ops_result, dict) else {}
        ops_new = "" if isinstance(ops_result, dict) else ops_result
        # 上面渲染的时候会根据 cropbox 减掉页面偏移得到真实坐标，这里输出的时候需要用 cm 把页面偏移加回来
        self.obj_patch[page.page_xref] = (
            f"q {ops_base}Q {_matrix_operands(1, 0, 0, 1, x0, y0)} cm {ops_new}"
        )
        for page_xref, translated_ops in deferred_ops.items():
            if page_xref not in self.obj_patch:
                raise ValueError(
                    f"deferred translation refers to unknown page xref {page_xref}"
                )
            self.obj_patch[page_xref] += translated_ops
        for obj in page.contents:
            self.obj_patch[obj.objid] = ""

    def render_contents(
        self,
        resources: Dict[object, object],
        streams: Sequence[object],
        ctm: Matrix = MATRIX_IDENTITY,
        initial_state=None,
    ) -> None:
        # 重载返回指令流
        """Render the content streams.

        This method may be called recursively.
        """
        # log.debug(
        #     "render_contents: resources=%r, streams=%r, ctm=%r",
        #     resources,
        #     streams,
        #     ctm,
        # )
        self.init_resources(resources)
        self.init_state(ctm)
        if initial_state is not None:
            # A Form inherits graphics and text state but uses its own CTM.
            self.set_current_state((ctm, *initial_state[1:]))
        return self.execute(list_value(streams))

    def execute(self, streams: Sequence[object]) -> None:
        # 重载返回指令流
        # A single vector plot can contain millions of drawing operators.
        # Buffer writes so growing a large page never requires copying
        # every preceding operator for each new coordinate.
        ops = StringIO()
        write = ops.write
        for stream in streams:
            filters = resolve1(stream_value(stream).get_any(("F", "Filter"), []))
            if isinstance(filters, list) and len(filters) > MAX_CONTENT_FILTER_LAYERS:
                raise PDFInterpreterError(
                    f"PDF 内容流过滤器超过 {MAX_CONTENT_FILTER_LAYERS} 层，已停止解析。"
                )
        try:
            parser = PDFContentParser(streams)
        except PSEOF:
            # empty page
            return
        while True:
            try:
                _, obj = parser.nextobject()
            except PSEOF:
                break
            if isinstance(obj, PSKeyword):
                name = keyword_name(obj)
                method = "do_%s" % name.replace("*", "_a").replace('"', "_w").replace(
                    "'",
                    "_q",
                )
                if hasattr(self, method):
                    func = getattr(self, method)
                    nargs = func.__code__.co_argcount - 1
                    if nargs:
                        args = self.pop(nargs)
                        # log.debug("exec: %s %r", name, args)
                        if len(args) == nargs:
                            if name == "EI" and isinstance(args[0], PDFStream):
                                if self._extract_fraction_image_rule(
                                    args[0], inline=True
                                ):
                                    continue
                                # Capture raw bytes before the device can decode
                                # the stream and discard its original rawdata.
                                inline_image = _serialize_inline_image(args[0])
                                func(*args)
                                write(inline_image)
                                continue
                            replacement = func(*args)
                            if name == "Do" and replacement == "n":
                                write("n ")
                                continue
                            if (
                                name == "Do"
                                and isinstance(replacement, str)
                                and replacement.startswith("%PDF2ZH_STENCIL_")
                            ):
                                write(replacement + "\n")
                            if not (
                                name[0] == "T"
                                or name in ['"', "'", "EI", "MP", "DP", "BMC", "BDC"]
                            ):  # 过滤 T 系列文字指令，因为 EI 的参数是 obj 所以也需要过滤（只在少数文档中画横线时使用），过滤 marked 系列指令
                                p = " ".join(_serialize_pdf_operand(x) for x in args)
                                write(f"{p} {name} ")
                    else:
                        # log.debug("exec: %s", name)
                        targs = func()
                        if targs is None:
                            targs = []
                        if not (name[0] == "T" or name in ["BI", "ID", "EMC"]):
                            p = " ".join(_serialize_pdf_operand(x) for x in targs)
                            if name in {"S", "f", "f*", "F"} and getattr(
                                self, "_pending_uri_underline_marker", ""
                            ):
                                write(self._pending_uri_underline_marker + "\n")
                                self._pending_uri_underline_marker = ""
                            if name in {"f", "f*", "F"} and getattr(
                                self, "_pending_orcid_badge_marker", ""
                            ):
                                write(self._pending_orcid_badge_marker + "\n")
                                self._pending_orcid_badge_marker = ""
                            if name in {"f", "f*", "F"} and getattr(
                                self, "_pending_filled_rule_marker", ""
                            ):
                                write(self._pending_filled_rule_marker + "\n")
                                self._pending_filled_rule_marker = ""
                            write(f"{p} {name} ")
                elif settings.STRICT:
                    error_msg = "Unknown operator: %r" % name
                    raise PDFInterpreterError(error_msg)
            else:
                self.push(obj)
        return ops.getvalue()
