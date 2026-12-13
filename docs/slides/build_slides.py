#!/usr/bin/env python3
"""Tạo bộ slide PowerPoint (.pptx, 16:9) cho Bài tập lớn môn Dữ liệu lớn.

Hệ thiết kế:
- Màu: navy là màu chủ đạo, teal là màu nhấn duy nhất; đỏ chỉ dùng cho kết quả xấu / lỗi.
- Không sọc, không thanh trang trí; thẻ phẳng một cấp, một bán kính bo góc.
- Tiêu đề 32 pt cùng vị trí trên mọi slide nội dung; chữ nội dung >= 14 pt.
- Biểu đồ vẽ native (PowerPoint chart / shape) từ số liệu benchmark trong artifacts/;
  riêng biểu đồ chuỗi thời gian B3 nhúng từ hình của báo cáo.
- Mỗi phần mở đầu bằng slide chuyển phần có thanh tiến trình 4 nút (motif của bộ slide).
- Số liệu chi tiết nằm trong speaker notes (View > Notes trong PowerPoint).

Chạy từ root repo:
    python3 docs/slides/build_slides.py
"""
import subprocess
import tempfile
from pathlib import Path

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_TICK_MARK
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

ROOT = Path(__file__).resolve().parents[2]
FIG_DIR = ROOT / "docs" / "report" / "figures"
OUT_PATH = ROOT / "docs" / "slides" / "presentation.pptx"

GV_NAME = "TS. Nguyễn Quang Hùng"
GROUP_NAME = "Nhóm 16"

SLIDE_W = Inches(13.333)
SLIDE_H = Inches(7.5)
FONT = "Arial"
ML = 0.6          # lề trái/phải (inch)
CW = 12.133       # bề rộng vùng nội dung
RADIUS = 0.1      # bán kính bo góc thống nhất (inch)


def I(v):
    return Inches(v)


def rgb(h):
    return RGBColor.from_string(h)


# Bảng màu
NAVY = rgb("1E3A5F")
NAVY_TINT = rgb("EEF2F7")
TEAL = rgb("0F766E")
TEAL_TINT = rgb("E6F4F2")
TEAL_ON_DARK = rgb("5EEAD4")
RED = rgb("B91C1C")
RED_TINT = rgb("FDF0F0")
INK = rgb("0F172A")
SLATE_600 = rgb("475569")
SLATE_500 = rgb("64748B")
SLATE_400 = rgb("94A3B8")
SLATE_300 = rgb("CBD5E1")
SLATE_200 = rgb("E2E8F0")
PANEL = rgb("F1F5F9")
WHITE = rgb("FFFFFF")

PARTS = [
    ("01", "Bài toán & dữ liệu"),
    ("02", "Kiến trúc & lưu trữ"),
    ("03", "Thực nghiệm & đánh giá"),
    ("04", "Demo & kết luận"),
]


def vn(x, d=0):
    """Định dạng số kiểu Việt Nam: 1.424.172 và 15,8."""
    s = f"{x:,.{d}f}"
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


# ---------------------------------------------------------------------------
# Hình khối & chữ
# ---------------------------------------------------------------------------
def _no_effects(shp):
    """Bỏ bóng đổ mặc định của theme để thẻ phẳng."""
    spPr = shp._element.spPr
    if spPr.find(qn("a:effectLst")) is None:
        etree.SubElement(spPr, qn("a:effectLst"))


def box(slide, x, y, w, h, fill=PANEL, line=None, line_pt=0.75, rounded=True, shape=None):
    st = shape or (MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE)
    shp = slide.shapes.add_shape(st, I(x), I(y), I(w), I(h))
    if st == MSO_SHAPE.ROUNDED_RECTANGLE:
        shp.adjustments[0] = min(0.5, RADIUS / min(w, h))
    if fill is None:
        shp.fill.background()
    else:
        shp.fill.solid()
        shp.fill.fore_color.rgb = fill
    if line is None:
        shp.line.fill.background()
    else:
        shp.line.color.rgb = line
        shp.line.width = Pt(line_pt)
    _no_effects(shp)
    tf = shp.text_frame
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    return shp


def _style(run, size, color, bold=False, italic=False):
    run.font.name = FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = color


ALIGN = {"l": PP_ALIGN.LEFT, "c": PP_ALIGN.CENTER, "r": PP_ALIGN.RIGHT}
ANCHOR = {"t": MSO_ANCHOR.TOP, "m": MSO_ANCHOR.MIDDLE, "b": MSO_ANCHOR.BOTTOM}


def fill_tf(tf, paras, size=16, color=INK, bold=False, align="l", spacing=1.1, after=0):
    """paras: str | list. Mỗi phần tử là str, list các run, hoặc dict(runs=..., size, color, bold, after, align).
    Một run là str hoặc (text, {size, color, bold, italic})."""
    if isinstance(paras, (str, dict)):
        paras = [paras]
    for i, para in enumerate(paras):
        opts = {}
        if isinstance(para, dict):
            opts = para
            runs = para.get("runs", para.get("text", ""))
        else:
            runs = para
        if isinstance(runs, (str, tuple)):
            runs = [runs]
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = ALIGN[opts.get("align", align)]
        p.line_spacing = opts.get("spacing", spacing)
        p.space_after = Pt(opts.get("after", after))
        p_size = opts.get("size", size)
        p_color = opts.get("color", color)
        p_bold = opts.get("bold", bold)
        for run in runs:
            txt, ro = (run, {}) if isinstance(run, str) else run
            r = p.add_run()
            r.text = txt
            _style(r, ro.get("size", p_size), ro.get("color", p_color), ro.get("bold", p_bold),
                   ro.get("italic", False))


def text(slide, x, y, w, h, paras, anchor="t", **kw):
    tb = slide.shapes.add_textbox(I(x), I(y), I(w), I(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = ANCHOR[anchor]
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    fill_tf(tf, paras, **kw)
    return tb


def circle(slide, cx, cy, d, label, fill=NAVY, color=WHITE, size=15, line=None):
    shp = box(slide, cx - d / 2, cy - d / 2, d, d, fill=fill, line=line, line_pt=1.5, shape=MSO_SHAPE.OVAL)
    tf = shp.text_frame
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.word_wrap = False
    fill_tf(tf, label, size=size, color=color, bold=True, align="c")
    return shp


def connector(slide, x1, y1, x2, y2, color=SLATE_400, width=1.5, arrow=True):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, I(x1), I(y1), I(x2), I(y2))
    c.line.color.rgb = color
    c.line.width = Pt(width)
    if arrow:
        ln = c.line._get_or_add_ln()
        tail = etree.SubElement(ln, qn("a:tailEnd"))
        tail.set("type", "triangle")
        tail.set("w", "med")
        tail.set("len", "med")
    return c


def picture(slide, path, x, y, w=None, h=None, border=True):
    with Image.open(path) as im:
        pw, ph = im.size
    if w is None:
        w = h * pw / ph
    if h is None:
        h = w * ph / pw
    pic = slide.shapes.add_picture(str(path), I(x), I(y), I(w), I(h))
    if border:
        pic.line.color.rgb = SLATE_200
        pic.line.width = Pt(0.75)
    return pic, w, h


def add_notes(slide, txt):
    slide.notes_slide.notes_text_frame.text = txt.strip()


# ---------------------------------------------------------------------------
# Khung slide
# ---------------------------------------------------------------------------
def content_slide(prs, part_idx, title, notes):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = WHITE
    text(s, ML, 0.42, CW, 0.75, title, anchor="m", size=32, bold=True, color=NAVY)
    num, name = PARTS[part_idx]
    text(s, ML, 7.0, 8.0, 0.3, f"{num}  ·  {name}", anchor="m", size=11, color=SLATE_500)
    add_notes(s, notes)
    s._page_number = True
    return s


def progress(slide, y, active, done_all=False):
    """Motif 4 nút: phần đang trình bày tô teal, phần đã qua tô trắng."""
    step = 3.05
    xs = [0.8 + i * step for i in range(4)]
    d = 0.52
    connector(slide, xs[0] + d / 2, y + d / 2, xs[-1] + d / 2, y + d / 2, color=rgb("3B5577"), width=2,
              arrow=False)
    for i, (num, name) in enumerate(PARTS):
        if done_all or i == active:
            fill, col, line, lab_col, lab_bold = TEAL_ON_DARK, NAVY, None, WHITE, True
        elif i < active:
            fill, col, line, lab_col, lab_bold = WHITE, NAVY, None, SLATE_300, False
        else:
            fill, col, line, lab_col, lab_bold = NAVY, SLATE_400, SLATE_400, SLATE_400, False
        circle(slide, xs[i] + d / 2, y + d / 2, d, num, fill=fill, color=col, size=13, line=line)
        text(slide, xs[i], y + d + 0.18, 2.8, 0.4, name, size=15, color=lab_col, bold=lab_bold)


def dark_slide(prs):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = NAVY
    return s


def divider(prs, part_idx, desc, notes):
    s = dark_slide(prs)
    num, name = PARTS[part_idx]
    text(s, 0.8, 1.35, 6, 1.0, num, size=66, bold=True, color=TEAL_ON_DARK)
    text(s, 0.8, 2.5, 11.5, 0.9, name, size=44, bold=True, color=WHITE)
    text(s, 0.8, 3.5, 10.5, 1.0, desc, size=20, color=SLATE_300, spacing=1.2)
    progress(s, 5.45, part_idx)
    add_notes(s, notes)
    return s


# ---------------------------------------------------------------------------
# Thành phần dữ liệu
# ---------------------------------------------------------------------------
def stat(slide, x, y, w, h, value, unit, label, sub="", color=TEAL, fill=PANEL, value_size=40):
    """Ô số liệu: số lớn + đơn vị nhỏ, nhãn đậm, chú thích."""
    if fill is not None:
        box(slide, x, y, w, h, fill=fill)
    pad = 0.25
    paras = [{"runs": [(value, {"size": value_size, "bold": True, "color": color}),
                       (unit, {"size": value_size * 0.45, "bold": True, "color": color})],
              "after": 4, "spacing": 1.0},
             {"runs": label, "size": 15, "bold": True, "color": INK, "after": 3}]
    if sub:
        paras.append({"runs": sub, "size": 14, "color": SLATE_600})
    text(slide, x + pad, y + pad * 0.8, w - 2 * pad, h - 1.6 * pad, paras, anchor="m")


def bar_rows(slide, x, y, rows, label_w, bar_max_w, row_h, vmax, label_size=16, sub_size=13,
             value_size=16, bar_h=0.36, right=None, value_w=1.6):
    """Biểu đồ thanh ngang vẽ bằng shape, thẳng hàng tuyệt đối với nhãn từng dòng.
    rows: (label, sub, value, value_text, color); right: (x, w, [text per row]) cột mô tả bên phải."""
    for i, (lab, sub, val, vtxt, col) in enumerate(rows):
        ry = y + i * row_h
        paras = [{"runs": lab, "size": label_size, "bold": True, "color": INK, "after": 2}]
        if sub:
            paras.append({"runs": sub, "size": sub_size, "color": SLATE_600})
        text(slide, x, ry, label_w - 0.2, row_h, paras, anchor="m")
        bx = x + label_w
        bw = max(0.04, bar_max_w * val / vmax)
        box(slide, bx, ry + (row_h - bar_h) / 2, bw, bar_h, fill=col, rounded=False)
        text(slide, bx + bw + 0.12, ry, value_w, row_h, vtxt, anchor="m", size=value_size, bold=True,
             color=col if col not in (SLATE_300, SLATE_400) else SLATE_600)
        if right:
            rx, rw, texts = right
            text(slide, rx, ry, rw, row_h, texts[i], anchor="m", size=15, color=SLATE_600)
        if i < len(rows) - 1:
            connector(slide, x, ry + row_h, (right[0] + right[1]) if right else bx + bar_max_w + 1.2,
                      ry + row_h, color=SLATE_200, width=0.75, arrow=False)


def _chart_no_fill(chart):
    cs = chart._chartSpace
    spPr = etree.fromstring(
        '<c:spPr xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>')
    chart_el = cs.find(qn("c:chart"))
    chart_el.addnext(spPr)


def column_chart(slide, x, y, w, h, categories, series, colors, labels=None, label_colors=None,
                 horizontal=False, legend=False, vmax=None, gap=70, overlap=-8, cat_size=14,
                 label_size=15):
    """Biểu đồ cột/thanh native, trục giá trị ẩn, nhãn số tự định dạng kiểu Việt Nam.
    colors[i]: màu series i (RGBColor) hoặc list màu theo từng điểm."""
    cd = CategoryChartData()
    cd.categories = categories
    for name, vals in series:
        cd.add_series(name, vals)
    ct = XL_CHART_TYPE.BAR_CLUSTERED if horizontal else XL_CHART_TYPE.COLUMN_CLUSTERED
    chart = slide.shapes.add_chart(ct, I(x), I(y), I(w), I(h), cd).chart
    _chart_no_fill(chart)
    chart.font.name = FONT
    chart.font.size = Pt(cat_size)
    chart.font.color.rgb = SLATE_600
    chart.has_title = False
    chart.has_legend = legend
    if legend:
        chart.legend.position = XL_LEGEND_POSITION.TOP
        chart.legend.include_in_layout = False
        chart.legend.font.size = Pt(14)
        chart.legend.font.color.rgb = SLATE_600
    plot = chart.plots[0]
    plot.gap_width = gap
    plot.overlap = overlap
    plot.vary_by_categories = False
    for si, s in enumerate(plot.series):
        s.invert_if_negative = False
        col = colors[si]
        if isinstance(col, list):
            s.format.fill.solid()
            s.format.fill.fore_color.rgb = col[0]
            for pi, c in enumerate(col):
                pt = s.points[pi]
                pt.format.fill.solid()
                pt.format.fill.fore_color.rgb = c
                pt.format.line.fill.background()
        else:
            s.format.fill.solid()
            s.format.fill.fore_color.rgb = col
        s.format.line.fill.background()
        if labels and labels[si]:
            for pi, txt in enumerate(labels[si]):
                dl = s.points[pi].data_label
                dl.has_text_frame = True
                dl.text_frame.text = txt
                lc = SLATE_600
                if label_colors and label_colors[si]:
                    lc = label_colors[si][pi] if isinstance(label_colors[si], list) else label_colors[si]
                _style(dl.text_frame.paragraphs[0].runs[0], label_size, lc, bold=True)
                dl.position = XL_LABEL_POSITION.OUTSIDE_END
    va = chart.value_axis
    va.visible = False
    va.has_major_gridlines = False
    va.has_minor_gridlines = False
    va.minimum_scale = 0
    if vmax:
        va.maximum_scale = vmax
    ca = chart.category_axis
    ca.has_major_gridlines = False
    ca.major_tick_mark = XL_TICK_MARK.NONE
    ca.format.line.color.rgb = SLATE_300
    ca.tick_labels.font.size = Pt(cat_size)
    ca.tick_labels.font.color.rgb = SLATE_600
    if horizontal:
        ca.reverse_order = True
    return chart


def _cell_borders(cell, top=None, bottom=None, left=None, right=None):
    """Viền ô bảng: mỗi cạnh là (màu hex, pt) hoặc None (không viền). Chèn trước phần fill theo schema."""
    tcPr = cell._tc.get_or_add_tcPr()
    for tag in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
        for e in tcPr.findall(qn(tag)):
            tcPr.remove(e)
    for idx, (tag, spec) in enumerate((("a:lnL", left), ("a:lnR", right), ("a:lnT", top), ("a:lnB", bottom))):
        ln = etree.Element(qn(tag))
        if spec is None:
            ln.set("w", "0")
            etree.SubElement(ln, qn("a:noFill"))
        else:
            color, pt = spec
            ln.set("w", str(int(Pt(pt))))
            sf = etree.SubElement(ln, qn("a:solidFill"))
            etree.SubElement(sf, qn("a:srgbClr")).set("val", color)
        tcPr.insert(idx, ln)


def table(slide, x, y, col_widths, header, rows, row_h=0.55, header_h=0.5, size=15, header_size=13,
          aligns=None):
    """Bảng kiểu biên tập: tiêu đề chữ xám đậm, kẻ ngang mảnh, không tô nền xen kẽ.
    Ô là str hoặc (text, {color, bold})."""
    n_rows, n_cols = len(rows) + 1, len(col_widths)
    gf = slide.shapes.add_table(n_rows, n_cols, I(x), I(y), I(sum(col_widths)),
                                I(header_h + row_h * len(rows)))
    tbl = gf.table
    tbl.first_row = False
    tbl.horz_banding = False
    aligns = aligns or ["l"] * n_cols
    for c, w in enumerate(col_widths):
        tbl.columns[c].width = I(w)
    tbl.rows[0].height = I(header_h)
    for r in range(1, n_rows):
        tbl.rows[r].height = I(row_h)
    for r in range(n_rows):
        for c in range(n_cols):
            cell = tbl.cell(r, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = WHITE
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = I(0.12 if c == 0 else 0.1)
            cell.margin_right = I(0.1)
            cell.margin_top = cell.margin_bottom = I(0.03)
            if r == 0:
                fill_tf(cell.text_frame, header[c], size=header_size, color=SLATE_500, bold=True,
                        align=aligns[c])
                _cell_borders(cell, bottom=("94A3B8", 1.0))
            else:
                val = rows[r - 1][c]
                txt, opts = (val, {}) if isinstance(val, str) else val
                fill_tf(cell.text_frame, txt, size=size, color=opts.get("color", INK),
                        bold=opts.get("bold", False), align=aligns[c])
                _cell_borders(cell, bottom=("E2E8F0", 0.75) if r < n_rows - 1 else None)
    return tbl


def heatmap(slide, x, y, labels, matrix, label_w=1.85, cell_w=0.5, row_h=0.43):
    """Ma trận tương quan dưới dạng bảng tô màu: âm → navy, dương → teal."""
    n = len(labels)
    gf = slide.shapes.add_table(n + 1, n + 1, I(x), I(y), I(label_w + n * cell_w), I((n + 1) * row_h))
    tbl = gf.table
    tbl.first_row = False
    tbl.horz_banding = False
    tbl.columns[0].width = I(label_w)
    for c in range(1, n + 1):
        tbl.columns[c].width = I(cell_w)
    for r in range(n + 1):
        tbl.rows[r].height = I(row_h)

    def mix(c1, c2, t):
        a = [int(c1[i:i + 2], 16) for i in (0, 2, 4)]
        b = [int(c2[i:i + 2], 16) for i in (0, 2, 4)]
        return "".join(f"{round(a[k] + (b[k] - a[k]) * t):02X}" for k in range(3))

    white_border = ("FFFFFF", 1.5)
    for r in range(n + 1):
        for c in range(n + 1):
            cell = tbl.cell(r, c)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = cell.margin_right = I(0.04)
            cell.margin_top = cell.margin_bottom = 0
            cell.fill.solid()
            if r == 0 or c == 0:
                cell.fill.fore_color.rgb = WHITE
                if r == 0 and c == 0:
                    txt = ""
                elif r == 0:
                    txt = str(c)
                else:
                    txt = f"{r}  {labels[r - 1]}"
                fill_tf(cell.text_frame, txt, size=13, color=SLATE_600, bold=(r == 0),
                        align="c" if r == 0 else "l")
            else:
                v = matrix[r - 1][c - 1]
                t = min(1.0, abs(v))
                hexc = mix("FFFFFF", "0F766E" if v >= 0 else "1E3A5F", t ** 0.9)
                cell.fill.fore_color.rgb = rgb(hexc)
                label = "1" if r == c else vn(v, 2).replace("-", "−")
                fill_tf(cell.text_frame, label, size=11, color=WHITE if t >= 0.55 else INK,
                        bold=t >= 0.55, align="c")
            _cell_borders(cell, top=white_border, bottom=white_border, left=white_border, right=white_border)
    return tbl


# ---------------------------------------------------------------------------
# Ảnh
# ---------------------------------------------------------------------------
def prepare_images(tmp: Path) -> dict:
    out = {}
    # Biểu đồ dự báo B3: render PDF rồi cắt bỏ tiêu đề matplotlib (đã có tiêu đề slide).
    prefix = tmp / "b3_forecast"
    subprocess.run(["pdftoppm", "-png", "-r", "250", "-singlefile",
                    str(FIG_DIR / "fig_b3_forecast_zone.pdf"), str(prefix)], check=True)
    with Image.open(prefix.with_suffix(".png")) as im:
        im.crop((0, 58, im.width, im.height)).save(tmp / "b3_forecast_crop.png")
    out["b3"] = tmp / "b3_forecast_crop.png"
    # Ảnh giao diện: cắt bỏ thanh điều hướng bên trái (chỉ giữ nội dung pipeline).
    crops = {
        "zone": ("ui_web_zone_pump.png", (240, 64, 1280, 983)),
        "alerts": ("ui_web_alerts.png", (240, 64, 1280, 560)),
        "health": ("ui_bigdata_p3.png", (288, 398, 1248, 572)),
    }
    for key, (name, rect) in crops.items():
        with Image.open(FIG_DIR / name) as im:
            im.convert("RGB").crop(rect).save(tmp / f"{key}.png")
        out[key] = tmp / f"{key}.png"
    # Logo trên nền trắng tròn (trang bìa nền tối).
    out["logo"] = FIG_DIR / "hcmut.png"
    return out


# ---------------------------------------------------------------------------
# Bộ slide
# ---------------------------------------------------------------------------
def build_presentation():
    prs = Presentation()
    prs.slide_width = SLIDE_W
    prs.slide_height = SLIDE_H

    with tempfile.TemporaryDirectory(prefix="slides_figs_") as tmp_dir:
        img = prepare_images(Path(tmp_dir))

        # =================================================================
        # 1. TRANG BÌA
        # =================================================================
        s = dark_slide(prs)
        box(s, 0.8, 0.7, 1.25, 1.25, fill=WHITE, shape=MSO_SHAPE.OVAL)
        picture(s, img["logo"], 0.8 + (1.25 - 0.86 * 2048 / 1959) / 2, 0.7 + (1.25 - 0.86) / 2, h=0.86,
                border=False)
        text(s, 2.35, 0.78, 9.5, 1.1, [
            {"runs": "ĐẠI HỌC QUỐC GIA THÀNH PHỐ HỒ CHÍ MINH", "size": 13, "color": SLATE_300},
            {"runs": "TRƯỜNG ĐẠI HỌC BÁCH KHOA", "size": 16, "bold": True, "color": WHITE},
            {"runs": "KHOA KHOA HỌC VÀ KỸ THUẬT MÁY TÍNH", "size": 13, "color": SLATE_300},
        ], anchor="m", spacing=1.25)
        text(s, 0.8, 2.55, 11.7, 0.4, "BÁO CÁO BÀI TẬP LỚN  ·  DỮ LIỆU LỚN (BIG DATA)", size=15, bold=True,
             color=TEAL_ON_DARK)
        text(s, 0.8, 3.0, 11.7, 1.45,
             ["Hệ thống thu thập và xử lý dữ liệu lớn", "cảm biến cho nhà kính thông minh"],
             size=36, bold=True, color=WHITE, spacing=1.1)
        text(s, 0.8, 4.55, 11.7, 0.45,
             "Kiến trúc Lambda  ·  Hồ dữ liệu Medallion  ·  Dự báo độ ẩm đất +30 phút",
             size=18, color=SLATE_300)
        text(s, 0.8, 5.65, 5.2, 1.2, [
            {"runs": "Giảng viên hướng dẫn", "size": 13, "color": SLATE_400, "after": 4},
            {"runs": GV_NAME, "size": 17, "bold": True, "color": WHITE},
        ])
        text(s, 6.3, 5.65, 4.6, 1.2, [
            {"runs": "Nhóm thực hiện", "size": 13, "color": SLATE_400, "after": 4},
            {"runs": GROUP_NAME, "size": 17, "bold": True, "color": WHITE},
        ])
        text(s, 10.0, 6.7, 2.73, 0.35, "TP. Hồ Chí Minh, 12/2026", size=13, color=SLATE_400, align="r")

        # =================================================================
        # PHẦN 01 — BÀI TOÁN & DỮ LIỆU
        # =================================================================
        divider(prs, 0, "Vì sao cần nền tảng Big Data, dữ liệu có đặc trưng gì và được kiểm soát "
                        "chất lượng ra sao.", """
Bài trình bày gồm 4 phần (thanh tiến trình phía dưới):
1. Bài toán & dữ liệu — thách thức, mục tiêu, đặc trưng 5V, tập dữ liệu, hợp đồng dữ liệu.
2. Kiến trúc & lưu trữ — kiến trúc Lambda, lưu trữ 3 tầng, độ tin cậy 5 chặng.
3. Thực nghiệm & đánh giá — E1–E4, chịu lỗi, tài nguyên, phát hiện bất thường B2, dự báo B3.
4. Demo & kết luận — giao diện, kịch bản demo, đối chiếu mục tiêu, hướng phát triển.
""")

        # ---- Bài toán & mục tiêu ----
        s = content_slide(prs, 0, "Vì sao cần một nền tảng Big Data?", """
Ba thách thức nếu dùng kiến trúc đơn khối:
- Realtime vs. lịch sử: truy vấn nhiều tuần và huấn luyện ML cạnh tranh I/O với dashboard cần < 50 ms.
- Dữ liệu biên không sạch: thiết bị gửi lại gây trùng, mất mạng gửi muộn, JSON hỏng; thiếu log bất biến thì bảng phục vụ bị bẩn.
- Hợp đồng phân mảnh: tên cảm biến, đơn vị, ngưỡng cảnh báo định nghĩa rời rạc giữa simulator, API, UI → sai lệch âm thầm.
Hướng giải quyết: Lambda tách realtime và lịch sử; log bất biến (Bronze); một hợp đồng dữ liệu chung.
Phạm vi: 3 nhà kính × 4 zone = 111 luồng đo, 12 bơm điều khiển hai chiều.
Mục tiêu định lượng (đối chiếu ở cuối bài): thông lượng ≥ 5.000 msg/s; E2E p95 ≤ 10 s (dưới ngưỡng stale 15 s); API đọc 1 giờ p95 < 50 ms; phục hồi < 60 s; 0 mất dữ liệu; chạy trên một máy 16 GiB không OOM.
""")
        text(s, ML, 1.5, 5.6, 0.35, "BA THÁCH THỨC", size=13, bold=True, color=TEAL)
        challenges = [
            ("Realtime và lịch sử tranh tài nguyên",
             "Dashboard cần phản hồi < 50 ms, trong khi truy vấn nhiều tuần và huấn luyện mô hình quét rất nhiều dữ liệu."),
            ("Dữ liệu từ biên không sạch",
             "Gói trùng do gửi lại, gói đến muộn khi mất mạng, JSON hỏng, cảm biến đo sai."),
            ("Định nghĩa dữ liệu bị phân mảnh",
             "Tên cảm biến, đơn vị, ngưỡng lệch nhau giữa simulator, Spark, API và giao diện."),
        ]
        for i, (head, body) in enumerate(challenges):
            y = 2.0 + i * 1.55
            circle(s, ML + 0.24, y + 0.24, 0.48, str(i + 1), size=16)
            text(s, ML + 0.75, y, 4.85, 1.45, [
                {"runs": head, "size": 18, "bold": True, "color": INK, "after": 4},
                {"runs": body, "size": 15, "color": SLATE_600},
            ])
        text(s, 6.85, 1.5, 5.88, 0.35, "MỤC TIÊU ĐO ĐƯỢC", size=13, bold=True, color=TEAL)
        targets = [
            ("≥ 5.000", " msg/s", "Thông lượng bền vững"),
            ("≤ 10", " s", "Độ trễ đầu–cuối p95"),
            ("< 50", " ms", "Truy vấn 1 giờ, p95"),
            ("< 60", " s", "Phục hồi sau sự cố"),
            ("0", "", "Bản ghi bị mất"),
            ("16", " GiB", "Một máy, 0 OOM"),
        ]
        for i, (v, u, lab) in enumerate(targets):
            x = 6.85 + (i % 2) * 3.04
            y = 2.0 + (i // 2) * 1.6
            stat(s, x, y, 2.84, 1.42, v, u, lab, color=NAVY, value_size=30)

        # ---- 5V ----
        s = content_slide(prs, 0, "Dữ liệu mang đủ đặc trưng 5V", """
- Volume: 1,44 triệu bản ghi/ngày ở chế độ demo; backfill 30 ngày đạt 43,4 triệu bản ghi → Silver Parquet nén còn 57,6 B/dòng.
- Velocity: 111 luồng, chu kỳ 2–60 s; micro-batch Spark 5 s cho E2E p95 ≈ 7 s.
- Variety: 10 loại cảm biến (cấp zone / nhà kính), trạng thái bơm, kết quả lệnh bất đồng bộ, nhãn ground truth và dữ liệu replay.
- Veracity: chèn 8 dạng lỗi có kiểm soát; 10 luật kiểm tra tách valid/invalid, giữ nguyên byte thô ở Bronze để kiểm toán.
- Value: cảnh báo 6 luật realtime, thống kê độ đủ dữ liệu theo ngày, phát hiện bất thường (F1 98,4%) và dự báo độ ẩm đất +30 phút.
Tổng 4 tập dữ liệu ≈ 72 triệu bản tin.
""")
        five_v = [
            ("Volume", "Khối lượng", "43,4", " triệu", "bản tin (30 ngày)",
             "Realtime 1,44 triệu bản tin mỗi ngày"),
            ("Velocity", "Tốc độ", "111", " luồng", "đo song song",
             "Chu kỳ 2–60 s; micro-batch 5 s, độ trễ p95 ≈ 7 s"),
            ("Variety", "Đa dạng", "10", " loại", "cảm biến",
             "Thêm trạng thái bơm, kết quả lệnh, nhãn lỗi và dữ liệu replay"),
            ("Veracity", "Tin cậy", "8", " dạng lỗi", "chèn có kiểm soát",
             "10 luật kiểm tra; byte thô luôn giữ ở Bronze để kiểm toán"),
            ("Value", "Giá trị", "+30", " phút", "dự báo độ ẩm đất",
             "Cùng cảnh báo realtime, thống kê ngày, phát hiện bất thường"),
        ]
        for i, (v, vi, num, unit, lab, desc) in enumerate(five_v):
            x = ML + i * 2.473
            box(s, x, 1.75, 2.293, 4.05)
            text(s, x + 0.25, 2.0, 1.85, 3.6, [
                {"runs": v, "size": 24, "bold": True, "color": NAVY, "after": 0},
                {"runs": vi, "size": 14, "color": SLATE_500, "after": 26},
                {"runs": [(num, {"size": 34, "bold": True, "color": TEAL}),
                          (unit, {"size": 16, "bold": True, "color": TEAL})], "after": 2, "spacing": 1.0},
                {"runs": lab, "size": 15, "bold": True, "color": INK, "after": 14},
                {"runs": desc, "size": 14, "color": SLATE_600},
            ])
        text(s, ML, 6.15, CW, 0.4, [[("Tổng cộng 4 tập dữ liệu ≈ 72 triệu bản tin", {"bold": True, "color": INK}),
                                    " — chi tiết ở trang sau."]], size=15, color=SLATE_600)

        # ---- Bốn tập dữ liệu ----
        s = content_slide(prs, 0, "Năm tập dữ liệu, tổng cộng ≈ 74 triệu bản tin", """
- demo (realtime): greenhouse_sim 3×4, 111 luồng, ~16,7 msg/s (~1,44 triệu/ngày); E4 đo 1.424.172 bản thô. Có 8 dạng lỗi ngẫu nhiên + nhãn ground_truth. Dùng cho giám sát realtime, E2, E4, kiểm thử chịu lỗi F1–F11.
- bf-14d (backfill 17–30/11, seed 42): 20.253.920 bản thô → 20.140.896 dòng Silver (1,06 GB); 334.132 nhãn lỗi. Kiểm định B2 trên quy mô 20 triệu bản ghi.
- bf-30d (backfill 01–30/10, seed 42): 43.389.770 bản thô → 43.148.159 dòng Silver (2,3 GB); tạo 102.168 mẫu 5 phút để huấn luyện & kiểm thử B3.
- intel-lab-2004 (Intel Berkeley Lab, 28/02–03/04/2004, 54 mote): 2.313.682 dòng (6,91 triệu tin). Lỗi phần cứng thật: 15,93% mẫu nhiệt độ và 11,51% mẫu độ ẩm ngoài dải; 5,83% khoảng cách gói > 90 s. Trạng thái: đã kiểm unit/Spark và dry-run, chưa chạy trên stack Docker đầy đủ.
- agc-2019 (Autonomous Greenhouse Challenge, WUR, CC0): cà chua trồng trên rockwool trong 6 khoang nhà kính thật ở Hà Lan, 16/12/2019–30/05/2020, 5 phút/dòng. 286.662 dòng → 2.251.035 tin (8/10 loại cảm biến, gh21–gh22). Chỉ 5 giá trị lỗi thật (CO2 −499 ppm, độ ẩm âm), 4,8% ô vùng rễ trống. Đã chạy 45,5 giờ trên cụm đầy đủ (1.202.241 tin, 0 mất), xem slide kết quả AGC 2019 ở phần 3.
""")
        text(s, ML, 1.5, 3.4, 0.35, "TẬP DỮ LIỆU", size=13, bold=True, color=SLATE_500)
        text(s, ML + 3.6, 1.5, 4.5, 0.35, "QUY MÔ (TRIỆU BẢN TIN)", size=13, bold=True, color=SLATE_500)
        text(s, 8.95, 1.5, 3.78, 0.35, "DÙNG ĐỂ", size=13, bold=True, color=SLATE_500)
        bar_rows(s, ML, 1.9, [
            ("demo (realtime)", "Simulator 3 nhà kính × 4 zone", 1.44, "1,4 / ngày", NAVY),
            ("bf-14d", "Backfill 14 ngày, seed 42", 20.25, "20,3", NAVY),
            ("bf-30d", "Backfill 30 ngày, seed 42", 43.39, "43,4", NAVY),
            ("intel-lab-2004", "Intel Berkeley Lab, 54 cảm biến thật", 6.91, "6,9", TEAL),
            ("agc-2019", "6 khoang nhà kính thật, Hà Lan", 2.25, "2,3", TEAL),
        ], label_w=3.6, bar_max_w=3.35, row_h=0.8, vmax=43.39, right=(8.95, 3.78, [
            "Giám sát realtime, đo độ trễ, kiểm thử chịu lỗi",
            "Kiểm định phát hiện bất thường (B2)",
            "Huấn luyện và kiểm thử dự báo (B3)",
            "Kiểm chứng pipeline với lỗi cảm biến thật",
            "Chạy 45,5 giờ trên cụm đầy đủ, 0 bản ghi mất",
        ]))
        box(s, ML, 6.0, CW, 0.75, fill=TEAL_TINT)
        text(s, ML + 0.3, 6.0, CW - 0.6, 0.75, [[
            ("Dữ liệu thật: ", {"bold": True, "color": TEAL}),
            "Intel Lab có 15,9% mẫu nhiệt độ lỗi; AGC 2019 lấy từ 6 khoang trồng cà chua — giữ nguyên lỗi."]],
            anchor="m", size=15, color=INK)

        # ---- Hợp đồng & chất lượng dữ liệu ----
        s = content_slide(prs, 0, "Một hợp đồng dữ liệu, ba lớp kiểm tra chất lượng", """
Hợp đồng chung (packages/contracts):
- sensor_catalog.json (10 cảm biến) sinh mã tự động cho core & Spark; thống nhất đơn vị, chu kỳ 2–60 s, stale_after_s, ngưỡng normal/critical.
- JSON Schema v1.1: sensor_event, raw_envelope (giữ nguyên byte gốc + parse_error), ground_truth, alert, pump_command_result.
- 1 bản CQL DDL (5 bảng Cassandra), redis_keys.json, lake.json (Medallion HDFS), OpenAPI. 19 contract test tự động.
Bộ chèn 8 dạng lỗi (ADR-0008): spike, duplicate, late, malformed (lỗi điểm); stuck, dropout, pump_fault, leak (lỗi kéo dài). RNG seed riêng, tách khỏi mô hình vật lý.
10 điều kiện kiểm tra (_validate) chia 3 cấp: envelope & cú pháp; schema & vật lý; thời gian. Hợp lệ → Silver/Cassandra; không hợp lệ → giữ ở Bronze để kiểm toán.
""")
        flow = [
            (ML, 3.1, "Hợp đồng chung", "packages/contracts", [
                "10 loại cảm biến: đơn vị, chu kỳ, ngưỡng",
                "5 JSON Schema cho sự kiện, cảnh báo, lệnh",
                "19 contract test tự động"]),
            (4.15, 2.9, "Dữ liệu đi vào", "có 8 dạng lỗi chèn chủ đích", [
                "Lỗi điểm: spike, duplicate, late, malformed",
                "Lỗi kéo dài: stuck, dropout, pump_fault, leak"]),
            (7.5, 2.6, "Kiểm tra 3 cấp", "10 luật trong Spark", [
                "1. Cú pháp: JSON, UTF-8, kích thước",
                "2. Schema & vật lý: loại, đơn vị, dải đo",
                "3. Thời gian: sai giờ, sự kiện tương lai"]),
        ]
        for i, (x, w, head, sub, items) in enumerate(flow):
            box(s, x, 1.6, w, 2.95)
            text(s, x + 0.22, 1.8, w - 0.44, 2.6, [
                {"runs": head, "size": 18, "bold": True, "color": NAVY, "after": 0},
                {"runs": sub, "size": 13, "color": SLATE_500, "after": 12},
                *[{"runs": it, "size": 14, "color": INK, "after": 8} for it in items],
            ])
            if i < 2:
                connector(s, x + w + 0.06, 3.075, flow[i + 1][0] - 0.06, 3.075)
        box(s, 10.55, 1.6, 2.18, 1.37, fill=TEAL_TINT)
        text(s, 10.75, 1.6, 1.9, 1.37, [{"runs": "Hợp lệ", "size": 17, "bold": True, "color": TEAL, "after": 2},
                                        {"runs": "→ Silver, Cassandra", "size": 14, "color": INK}], anchor="m")
        box(s, 10.55, 3.18, 2.18, 1.37, fill=RED_TINT)
        text(s, 10.75, 3.18, 1.9, 1.37, [{"runs": "Không hợp lệ", "size": 17, "bold": True, "color": RED, "after": 2},
                                         {"runs": "→ giữ ở Bronze để kiểm toán", "size": 14, "color": INK}],
             anchor="m")
        connector(s, 10.16, 3.0, 10.49, 2.3)
        connector(s, 10.16, 3.15, 10.49, 3.85)
        outcomes = [
            ("Không lệch định nghĩa", "Simulator, Spark, API và web cùng sinh mã từ một catalog."),
            ("Tái lập được", "Lỗi dùng seed riêng; nhãn đúng đi qua Kafka để chấm điểm phát hiện bất thường."),
            ("Không mất dữ liệu gốc", "Byte thô luôn nằm ở Bronze, có thể xử lý lại bất cứ lúc nào."),
        ]
        for i, (head, body) in enumerate(outcomes):
            x = ML + i * 4.14
            text(s, x, 5.0, 3.85, 1.6, [
                {"runs": head, "size": 17, "bold": True, "color": TEAL, "after": 4},
                {"runs": body, "size": 15, "color": SLATE_600},
            ])

        # =================================================================
        # PHẦN 02 — KIẾN TRÚC & LƯU TRỮ
        # =================================================================
        divider(prs, 1, "Luồng dữ liệu đi từ cảm biến tới giao diện thế nào, lưu ở đâu, "
                        "và vì sao không mất bản ghi nào.", """
Phần 2: kiến trúc Lambda tổng thể, lưu trữ 3 tầng nóng – ấm – lạnh, và cơ chế đảm bảo không mất, không trùng qua 5 chặng truyền.
""")

        # ---- Kiến trúc Lambda ----
        s = content_slide(prs, 1, "Kiến trúc Lambda: một luồng vào, hai nhánh xử lý", """
- Nguồn IoT: simulator (3×4, 111 luồng), replay Intel Lab (gh11–gh13) và replay AGC 2019 (gh21–gh22).
- Mosquitto 2.0: MQTT QoS 1, persistent session. mqtt_bridge: uplink chỉ PUBACK sau khi Kafka ACK; downlink commit offset sau PUBACK.
- Apache Kafka 3.8 (KRaft), 8 topic: iot.sensor.raw (6 partition, key=device_id, giữ 7 ngày), iot.alerts, iot.sim.ground_truth, iot.actuator.*.
- Speed layer — spark_streaming (local[4], trigger 5 s): Q5 → Redis (latest), Q2 → Cassandra (bản ghi hợp lệ, TTL 30 ngày), Q3 → Cassandra (tổng hợp 1 phút, watermark 2 phút), Q4 → Kafka & Cassandra (6 luật cảnh báo có trạng thái).
- Batch layer — spark_bronze (local[2]) ghi HDFS Bronze (Q1, Q6); spark_batch chạy B0 (Silver, mỗi 15 phút) → B1 (thống kê ngày) → B2 (tương quan & bất thường, hằng ngày) và B3 (dự báo, thứ Hai). Điều phối bằng lịch + khóa flock (ADR-0013), thay Airflow, tiết kiệm 1,5–2 GiB RAM.
- ADR-0006: tách spark_bronze khỏi spark_streaming để sự cố ghi lake không chặn luồng realtime.
- Phục vụ: data_processor (FastAPI, 11 API) → API Gateway (Go, JWT + RBAC) → Web React. Lệnh bơm đi ngược lại: Web → Gateway → data_processor (trọng tài manual > schedule > auto, giữ quyền 900 s) → Kafka → mqtt_bridge → thiết bị.
""")
        row_a = [("Nguồn IoT", "Simulator · Intel Lab · AGC"), ("Mosquitto", "MQTT QoS 1, phiên bền"),
                 ("mqtt_bridge", "PUBACK sau khi Kafka ghi"), ("Apache Kafka", "8 topic · lưu 7 ngày")]
        bw, gap = 2.73, 0.4
        for i, (head, sub) in enumerate(row_a):
            x = ML + i * (bw + gap)
            hub = i == 3
            b = box(s, x, 1.5, bw, 0.8, fill=NAVY if hub else PANEL)
            b.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            fill_tf(b.text_frame, [{"runs": head, "size": 16, "bold": True, "color": WHITE if hub else NAVY},
                                   {"runs": sub, "size": 13, "color": SLATE_300 if hub else SLATE_600}], align="c")
            if i < 3:
                connector(s, x + bw + 0.05, 1.9, x + bw + gap - 0.05, 1.9)
        kafka_cx = ML + 3 * (bw + gap) + bw / 2
        lane_w = 5.93
        speed_x, batch_x = ML, ML + lane_w + 0.27
        speed_cx, batch_cx = speed_x + lane_w / 2, batch_x + lane_w / 2
        connector(s, kafka_cx, 2.3, kafka_cx, 2.6, arrow=False)
        connector(s, speed_cx, 2.6, kafka_cx, 2.6, arrow=False)
        connector(s, speed_cx, 2.6, speed_cx, 2.88)
        connector(s, batch_cx, 2.6, batch_cx, 2.88)
        lanes = [
            (speed_x, TEAL_TINT, TEAL, "Speed layer · Spark Streaming", "micro-batch 5 giây", [
                "→ Redis: giá trị mới nhất của 111 luồng",
                "→ Cassandra: bản ghi hợp lệ, tổng hợp 1 phút",
                "→ Kafka: 6 luật cảnh báo có trạng thái"],
             "Tách riêng nhánh batch: ghi lake chậm không làm trễ realtime"),
            (batch_x, NAVY_TINT, NAVY, "Batch layer · Spark Bronze + Batch", "lịch tự động", [
                "→ HDFS Bronze: byte thô, bất biến",
                "→ Silver: lọc hợp lệ, khử trùng mỗi 15 phút",
                "→ Gold: thống kê ngày, bất thường, dự báo"],
             "Khóa flock thay Airflow, tiết kiệm 1,5–2 GiB RAM"),
        ]
        for x, bg, col, head, sub, items, note in lanes:
            box(s, x, 2.92, lane_w, 2.18, fill=bg)
            text(s, x + 0.3, 3.05, lane_w - 0.6, 0.45, [[(head, {"size": 17, "bold": True, "color": col}),
                                                          ("   " + sub, {"size": 13, "color": SLATE_600})]])
            text(s, x + 0.3, 3.55, lane_w - 0.6, 1.1, [{"runs": it, "size": 15, "color": INK, "after": 4}
                                                        for it in items])
            text(s, x + 0.3, 4.68, lane_w - 0.6, 0.32, note, size=13, color=SLATE_600)
        store_w = 3.91
        stores = [("Redis", "nóng · < 5 ms"), ("Cassandra", "ấm · 15,8 ms"), ("HDFS", "lạnh · Bronze / Silver / Gold")]
        for i, (head, sub) in enumerate(stores):
            x = ML + i * (store_w + 0.2)
            b = box(s, x, 5.38, store_w, 0.72, fill=PANEL)
            b.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
            fill_tf(b.text_frame, [[(head, {"size": 16, "bold": True, "color": NAVY}),
                                    ("   " + sub, {"size": 13, "color": SLATE_600})]], align="c")
        for ax in (2.4, 5.6):           # speed → Redis, Cassandra
            connector(s, ax, 5.1, ax, 5.34)
        for ax in (7.7, 10.7):          # batch → Cassandra (thống kê ngày), HDFS
            connector(s, ax, 5.1, ax, 5.34)
        text(s, ML, 6.28, CW, 0.4, [[("Phục vụ:  ", {"bold": True, "color": NAVY}),
                                     "data_processor (FastAPI, 11 API)   →   API Gateway (Go, JWT + RBAC)   →   "
                                     "Web React (giám sát, cảnh báo, điều khiển bơm)"]], size=14, color=SLATE_600,
             align="c")

        # ---- Lưu trữ 3 tầng ----
        s = content_slide(prs, 1, "Lưu trữ 3 tầng: mỗi tầng một kiểu truy vấn", """
Tầng nóng — Redis 7: tra cứu O(1) < 5 ms cho 111 luồng (/latest, /zones); script Lua chỉ ghi đè khi (event_time, seq) mới hơn; giữ khóa bơm 900 s, nhật ký lệnh, pipeline metrics (AOF 1 s).
Tầng ấm — Cassandra 4.1 (TWCS): 5 bảng query-first — sensor_readings (30 ngày), agg_1m (90 ngày), alerts (30 ngày), daily_stats (400 ngày), forecast (7 ngày). Khóa phân vùng chứa ngày UTC. TWCS nén còn 64,97 B/bản ghi. Trung vị truy vấn cửa sổ 1 giờ 15,84 ms (E4).
Tầng lạnh — HDFS 3.4 Medallion: Bronze thô bất biến (giữ cả invalid, 242,86 B/bản ghi, 365 ngày); Silver lọc valid & khử trùng, Parquet Snappy 57,63 B/bản ghi (nhỏ hơn Kafka 4,8×); Gold: hourly_features, correlation, anomalies, features_5m, models. Backfill cô lập ở /iot/backfills/{run_id} (ADR-0011).
""")
        tiers = [
            ("TẦNG NÓNG", "Redis 7", "Trạng thái tức thời", "< 5", " ms", "mỗi lần đọc",
             ["111 khóa mới nhất, tra cứu O(1)", "Lua chặn ghi đè bản ghi cũ",
              "Khóa quyền bơm 900 s"]),
            ("TẦNG ẤM", "Cassandra 4.1", "Lịch sử gần, giữ 7–400 ngày", "15,8", " ms", "trung vị truy vấn 1 giờ",
             ["5 bảng thiết kế theo truy vấn", "Phân vùng theo ngày UTC", "Nén TWCS còn 65 B/bản ghi"]),
            ("TẦNG LẠNH", "HDFS Medallion", "Phân tích dài hạn, học máy", "57,6", " B", "mỗi bản ghi Silver (Snappy)",
             ["Bronze: thô, bất biến, 365 ngày", "Silver: hợp lệ, đã khử trùng", "Gold: đặc trưng và mô hình"]),
        ]
        for i, (lvl, tech, use, num, unit, mlab, items) in enumerate(tiers):
            x = ML + i * 4.12
            box(s, x, 1.55, 3.893, 4.75)
            text(s, x + 0.3, 1.8, 3.3, 4.35, [
                {"runs": lvl, "size": 13, "bold": True, "color": SLATE_500, "after": 2},
                {"runs": tech, "size": 24, "bold": True, "color": NAVY, "after": 2},
                {"runs": use, "size": 15, "color": SLATE_600, "after": 22},
                {"runs": [(num, {"size": 44, "bold": True, "color": TEAL}),
                          (unit, {"size": 20, "bold": True, "color": TEAL})], "spacing": 1.0, "after": 0},
                {"runs": mlab, "size": 14, "color": SLATE_600, "after": 22},
                *[{"runs": "•  " + it, "size": 15, "color": INK, "after": 8} for it in items],
            ])

        # ---- Độ tin cậy 5 chặng ----
        s = content_slide(prs, 1, "Không mất, không trùng qua 5 chặng truyền", """
1. Thiết bị → Mosquitto: QoS 1, clean_session=false, hàng đợi 10.000 gói, message_id cố định. Broker đệm ~10 phút ở 16,7 msg/s khi bridge ngắt.
2. Bridge → Kafka: acks=all, idempotence=true; chỉ PUBACK sau Kafka ACK. Bridge chết trước ACK → Mosquitto gửi lại; nhận lại không trùng.
3. Kafka → Spark Q1–Q5: checkpoint WAL, upsert Cassandra, Lua Redis, _spark_metadata. SIGKILL phục hồi 40,62 s (F3), bù sạch offset (0 mất / 0 trùng).
4. Serving API: Redis timeout 3 s (F6), tự tái tạo session Cassandra (F5). DB tắt trả 503 tức thì; tự về HTTP 200 sau 14,7–17,1 s.
5. Lệnh bơm (downlink): commit offset sau PUBACK; thiết bị lưu SIM_STATE_FILE (fsync) để lọc trùng command_id. Chết sau PUBACK → giao lại cùng lệnh → bơm bật đúng 1 lần (F11). Trọng tài ưu tiên manual > schedule > auto, giữ quyền 900 s tại Redis.
""")
        hops = [
            ("Thiết bị → MQTT","QoS 1, phiên bền, hàng đợi 10.000 gói", "Broker giữ ~10 phút dữ liệu khi bridge ngắt"),
            ("Bridge → Kafka", "acks=all + idempotence; PUBACK chỉ sau khi Kafka ghi", "Mosquitto gửi lại, Kafka không tạo bản trùng"),
            ("Kafka → Spark", "Checkpoint, upsert Cassandra, Lua Redis", "Phục hồi sau 40,6 s, 0 mất / 0 trùng"),
            ("Serving API", "Timeout Redis 3 s, tự tạo lại phiên Cassandra", "Trả 503 ngay, tự về 200 sau 15–17 s"),
            ("Lệnh bơm", "Commit sau PUBACK, thiết bị lọc trùng command_id", "Gửi lại cùng lệnh → bơm bật đúng 1 lần"),
        ]
        col_w, col_gap = 2.3, 0.158
        node_y = 1.85
        connector(s, ML + col_w / 2, node_y, ML + 4 * (col_w + col_gap) + col_w / 2, node_y, color=SLATE_300,
                  width=2, arrow=False)
        for i, (head, mech, crash) in enumerate(hops):
            x = ML + i * (col_w + col_gap)
            circle(s, x + col_w / 2, node_y, 0.5, str(i + 1), size=16)
            box(s, x, 2.35, col_w, 3.55)
            text(s, x + 0.2, 2.52, col_w - 0.4, 0.4, head, size=16, bold=True, color=NAVY)
            text(s, x + 0.2, 3.05, col_w - 0.4, 1.4, [
                {"runs": "CƠ CHẾ", "size": 12, "bold": True, "color": SLATE_500, "after": 2},
                {"runs": mech, "size": 14, "color": INK},
            ])
            text(s, x + 0.2, 4.5, col_w - 0.4, 1.3, [
                {"runs": "KHI TIẾN TRÌNH SẬP", "size": 12, "bold": True, "color": SLATE_500, "after": 2},
                {"runs": crash, "size": 14, "bold": True, "color": TEAL},
            ])
        box(s, ML, 6.08, CW, 0.65, fill=TEAL_TINT)
        text(s, ML + 0.3, 6.08, CW - 0.6, 0.65, [[("Nguyên tắc chung: ", {"bold": True, "color": TEAL}),
                                                  "chỉ xác nhận khi chặng sau đã ghi bền, và mọi lần ghi đều idempotent."]],
             anchor="m", size=16, color=INK)

        # =================================================================
        # PHẦN 03 — THỰC NGHIỆM & ĐÁNH GIÁ
        # =================================================================
        divider(prs, 2, "Hiệu năng (E1–E4), chịu lỗi, dữ liệu nhà kính thật, tài nguyên, và chất lượng "
                        "phân tích (phát hiện bất thường B2, dự báo B3).", """
Phần 3: các thực nghiệm đo trên một máy 16 GiB RAM. Số liệu gốc nằm trong artifacts/bench, artifacts/fault, artifacts/replay, artifacts/resources.
""")

        # ---- E1 ----
        s = content_slide(prs, 2, "E1 · Tải bền vững ≈ 2.000 msg/s, trần do bộ phát", """
Bậc tải 5 phút (r100 → r5000), đo tốc độ vào Kafka:
- r100: 98,7 · r500: 499,0 · r1000: 998,4 · r2000: 1.990,8 · r5000: 2.973,4 msg/s.
- E2E p95 theo bậc: 8,50 · 7,19 · 6,51 · 7,05 s; ở r5000 vọt lên 94,3 s do bộ phát nghẽn.
- E1_r2000 chạy 15 phút: tải bền vững 1.994,72 msg/s; E2E p95 = 6,93 s; lag slope = 0; 0 OOM.
- E1_r5000: chỉ đạt 2.973,37 msg/s (59,7% mục tiêu) — nghẽn ở simulator đơn tiến trình paho-mqtt (CPU 142%), không phải Spark.
""")
        text(s, ML, 1.5, 7.9, 0.35, "Tốc độ vào Kafka so với mức tải mục tiêu (msg/s)", size=14, color=SLATE_600)
        column_chart(s, ML - 0.1, 1.85, 8.1, 4.85, ["100", "500", "1.000", "2.000", "5.000"], [
            ("Mục tiêu", (100, 500, 1000, 2000, 5000)),
            ("Thực tế vào Kafka", (98.69, 499.05, 998.44, 1990.76, 2973.37)),
        ], colors=[SLATE_300, [NAVY, NAVY, NAVY, NAVY, RED]],
            labels=[None, ["99", "499", "998", "1.991", "2.973"]],
            label_colors=[None, [NAVY, NAVY, NAVY, NAVY, RED]], legend=True, vmax=5600, gap=55, overlap=-5)
        stat(s, 8.85, 1.85, 3.88, 2.3, "1.995", " msg/s", "Tải bền vững trong 15 phút",
             "Độ trễ p95 6,9 s · lag không tăng · 0 OOM", color=TEAL, value_size=40)
        stat(s, 8.85, 4.4, 3.88, 2.3, "2.973", " msg/s", "Trần ở mức 5.000 msg/s",
             "Nghẽn ở bộ phát MQTT một tiến trình, không phải Spark", color=RED, value_size=40)

        # ---- E2 ----
        s = content_slide(prs, 2, "E2 · Trigger 5 giây: đạt mục tiêu, CPU giảm một nửa", """
- Trigger 1 s: E2E p95 = 4,53 s nhưng CPU Spark tăng lên 166,24%.
- Trigger 5 s (mặc định): E2E p95 = 7,08 s (< 10 s; cộng chu kỳ poll 5 s của web vẫn dưới ngưỡng stale 15 s); CPU 80,71%.
- Trigger 10 s: CPU 50,23% nhưng E2E p95 = 13,05 s, vượt mục tiêu 10 s.
Tải demo 3×4 (~16,8 msg/s), mỗi cấu hình đo 10 phút.
""")
        text(s, ML, 1.5, 4.3, 0.35, "Độ trễ đầu–cuối p95 (giây)", size=14, color=SLATE_600)
        column_chart(s, ML - 0.1, 1.85, 4.5, 4.4, ["1 s", "5 s", "10 s"],
                     [("E2E p95", (4.53, 7.08, 13.05))], colors=[[SLATE_300, TEAL, RED]],
                     labels=[["4,5", "7,1", "13,1"]], label_colors=[[SLATE_600, TEAL, RED]], vmax=15, gap=60)
        text(s, ML, 6.3, 4.3, 0.35, "Mục tiêu ≤ 10 s · trục ngang: chu kỳ trigger", size=13, color=SLATE_500)
        text(s, 5.2, 1.5, 4.3, 0.35, "CPU trung bình của Spark Streaming (%)", size=14, color=SLATE_600)
        column_chart(s, 5.1, 1.85, 4.5, 4.4, ["1 s", "5 s", "10 s"],
                     [("CPU", (166.24, 80.71, 50.23))], colors=[[SLATE_300, TEAL, SLATE_300]],
                     labels=[["166", "81", "50"]], label_colors=[[SLATE_600, TEAL, SLATE_600]], vmax=190, gap=60)
        box(s, 9.9, 1.85, 2.83, 4.85, fill=TEAL_TINT)
        text(s, 10.15, 2.05, 2.35, 4.5, [
            {"runs": "Chọn 5 s", "size": 28, "bold": True, "color": TEAL, "after": 14},
            {"runs": [("1 s: ", {"bold": True}), "nhanh nhất nhưng CPU gấp đôi"], "size": 15, "after": 10},
            {"runs": [("5 s: ", {"bold": True, "color": TEAL}), "p95 7,1 s, CPU 81%"], "size": 15, "after": 10},
            {"runs": [("10 s: ", {"bold": True, "color": RED}), "p95 13,1 s, vượt mục tiêu"], "size": 15, "after": 18},
            {"runs": "Cộng chu kỳ làm mới 5 s của web vẫn dưới ngưỡng dữ liệu cũ 15 s.", "size": 14,
             "color": SLATE_600},
        ], color=INK)

        # ---- E3 ----
        s = content_slide(prs, 2, "E3 · Thêm lõi CPU giúp mỗi micro-batch xong sớm hơn", """
Cùng tải ~2.000 msg/s, so sánh Spark local[2] và local[4]:
- Q2 (ghi Cassandra): 3.746 → 2.630 ms (−29,8%).
- Q4 (luật cảnh báo có trạng thái): 4.844 → 3.693 ms (−23,8%).
Cả hai đều < trigger 5 s; với 2 lõi Q4 sát ngưỡng.
""")
        text(s, ML, 1.5, 7.4, 0.35, "Thời gian xử lý trung bình mỗi micro-batch (giây)", size=14, color=SLATE_600)
        column_chart(s, ML - 0.1, 1.85, 7.6, 4.85, ["Q2 · ghi Cassandra", "Q4 · luật cảnh báo"], [
            ("2 lõi", (3.746, 4.844)), ("4 lõi", (2.630, 3.693)),
        ], colors=[SLATE_300, TEAL], labels=[["3,7 s", "4,8 s"], ["2,6 s", "3,7 s"]],
            label_colors=[SLATE_600, TEAL], legend=True, vmax=5.8, gap=80, overlap=-8)
        box(s, 8.4, 1.85, 4.33, 4.85)
        text(s, 8.7, 2.05, 3.75, 4.45, [
            {"runs": "Vì sao quan trọng", "size": 18, "bold": True, "color": NAVY, "after": 10},
            {"runs": "Trigger 5 s nghĩa là mỗi micro-batch phải xong trong vòng 5 s.", "size": 15, "after": 8},
            {"runs": "Với 2 lõi, Q4 mất 4,8 s — sát ngưỡng.", "size": 15, "after": 8},
            {"runs": "Với 4 lõi, Q4 còn 3,7 s, dư hơn 1 s.", "size": 15, "after": 22},
            {"runs": [("−24 đến −30", {"size": 36, "bold": True, "color": TEAL}),
                      ("%", {"size": 18, "bold": True, "color": TEAL})], "spacing": 1.0, "after": 2},
            {"runs": "thời gian mỗi micro-batch", "size": 15, "bold": True, "color": INK},
        ], color=INK, anchor="m")

        # ---- E4 ----
        s = content_slide(prs, 2, "E4 · Không mất dòng nào, Silver nhỏ hơn 4,8 lần", """
Đo ngày 2026-12-06:
- Toàn vẹn: Kafka = HDFS Bronze = 1.424.172 bản ghi; B0 lọc 531 lỗi + 4.434 trùng → Silver = Cassandra = 1.419.207 dòng.
- Dung lượng: 276,98 B (Kafka) → 242,86 B (Bronze) → 57,63 B (Silver Parquet Snappy, giảm 4,8×); Cassandra TWCS 64,97 B/bản ghi.
- Truy vấn 20 cửa sổ 1 giờ: API Cassandra trung vị 15,84 ms (lượt 2; p95 17,84 ms) so với Spark SQL 195,01 ms → nhanh ~12×.
""")
        box(s, ML, 1.5, CW, 0.8, fill=TEAL_TINT)
        text(s, ML + 0.3, 1.5, CW - 0.6, 0.8, [[
            ("Kafka = Bronze = 1.424.172", {"bold": True, "color": TEAL}), " bản ghi   →   ",
            ("Silver = Cassandra = 1.419.207", {"bold": True, "color": TEAL}),
            " (đã lọc 531 lỗi và 4.434 bản trùng)"]], anchor="m", size=16, color=INK)
        text(s, ML, 2.65, 6.0, 0.35, "Dung lượng mỗi bản ghi qua các tầng (byte)", size=14, color=SLATE_600)
        column_chart(s, ML - 0.1, 3.0, 6.2, 3.7, ["Kafka", "Bronze", "Silver", "Cassandra"],
                     [("Byte/bản ghi", (276.98, 242.86, 57.63, 64.97))],
                     colors=[[SLATE_300, SLATE_300, TEAL, SLATE_300]],
                     labels=[["277", "243", "57,6", "65"]], label_colors=[[SLATE_600, SLATE_600, TEAL, SLATE_600]],
                     vmax=320, gap=55)
        text(s, 7.1, 2.65, 5.63, 0.35, "Truy vấn cửa sổ 1 giờ, trung vị (ms)", size=14, color=SLATE_600)
        bar_rows(s, 7.1, 3.1, [
            ("API Cassandra", "", 15.84, "15,8 ms", TEAL),
            ("Spark SQL", "", 195.01, "195 ms", SLATE_400),
        ], label_w=2.15, bar_max_w=2.3, row_h=0.95, vmax=195.01, label_size=15, value_w=1.1)
        text(s, 7.1, 5.2, 5.63, 1.2, [
            {"runs": [("Nhanh hơn ~12 lần", {"bold": True, "color": TEAL}),
                      " — dashboard đọc thẳng Cassandra, Spark chỉ dùng cho phân tích dài hạn."]},
        ], size=15, color=INK)

        # ---- Chịu lỗi ----
        s = content_slide(prs, 2, "Chịu lỗi: 11/11 kịch bản đạt, không mất, không trùng", """
Lượt đầu 9/11 đạt; F5 và F6 phát hiện 2 lỗi thật ở tầng API:
- F5: sau khi Cassandra khởi động lại, API giữ phiên kết nối cũ → HTTP 503 quá 180 s. Vá: hủy và tạo lại phiên khi mất cụm → còn 17,08 s.
- F6: khi Redis tắt, API treo > 45 s do thiếu timeout và /health async gọi I/O đồng bộ. Vá: timeout 3 s, tách khỏi event-loop → trả 503 ngay, phục hồi 14,67 s.
Sau khi vá: F1–F8 (đường ống dữ liệu) và F9–F11 (điều khiển bơm) đều PASS. Fault-matrix chạy tự động, tái lập được.
""")
        box(s, ML, 1.55, 3.3, 5.15, fill=TEAL_TINT)
        text(s, ML + 0.2, 1.75, 2.9, 4.75, [
            {"runs": "11/11", "size": 64, "bold": True, "color": TEAL, "align": "c", "spacing": 1.0},
            {"runs": "kịch bản đạt", "size": 20, "bold": True, "color": INK, "align": "c", "after": 6},
            {"runs": "Chạy tự động, tái lập được", "size": 14, "color": SLATE_600, "align": "c", "after": 30},
            {"runs": "2 lỗi thật được tìm ra và vá", "size": 15, "bold": True, "color": NAVY, "align": "c",
             "after": 2},
            {"runs": "(F5, F6 ở tầng API)", "size": 14, "color": SLATE_600, "align": "c"},
        ], anchor="m")
        ok = ("0 mất · 0 trùng", {"color": TEAL, "bold": True})
        table(s, 4.2, 1.55, [5.05, 1.45, 2.03], ["KỊCH BẢN", "PHỤC HỒI", "KẾT QUẢ"], [
            ["F1 · Tắt cầu nối MQTT 60 s", "46,1 s", ok],
            ["F2 · Khởi động lại Kafka", "84,8 s", ok],
            ["F3 · Dừng đột ngột Spark Streaming", "40,6 s", ok],
            ["F4 · Dừng đột ngột Spark Bronze", "63,1 s", ok],
            ["F5 · Tắt Cassandra 2 phút", "17,1 s", ("Đã vá lỗi API", {"color": NAVY, "bold": True})],
            ["F6 · Tắt Redis 2 phút", "14,7 s", ("Đã vá lỗi API", {"color": NAVY, "bold": True})],
            ["F7 · Tắt HDFS DataNode 2 phút", "24,8 s", ok],
            ["F8 · Tắt bộ mô phỏng 60 s", "27,2 s", ("Cảnh báo tự đóng", {"color": TEAL, "bold": True})],
            ["F9–F11 · Lặp lệnh, quá hạn, đứt downlink", "17–76 s", ("Bơm bật đúng 1 lần", {"color": TEAL, "bold": True})],
        ], row_h=0.515, header_h=0.5, size=14, aligns=["l", "r", "l"])

        # ---- AGC 2019: dữ liệu nhà kính thật ----
        s = content_slide(prs, 2, "AGC 2019 · 1,2 triệu bản tin thật, không mất bản nào", """
Phát lại tập Autonomous Greenhouse Challenge 2019 (WUR, CC0): cà chua trồng trên rockwool trong 6 khoang nhà kính thật ở Hà Lan, 5 phút/dòng, 8/10 loại cảm biến → gh21/z1–z4, gh22/z1–z2, phát nhanh ×60.
- Chạy trên cụm đầy đủ, song song simulator: 11/12 16:11 → 13/12 13:39 UTC (45 giờ 28 phút); dừng chủ động khi đã phát 88,3/166 ngày dữ liệu (16/12/2019–13/03/2020).
- Bộ phát: 152.466 dòng / 1.202.241 bản tin, dropped = 0, 9,46 msg/s khi đang phát.
- Cassandra: 1.202.236 bản ghi hợp lệ. 5 bản còn lại đúng là 5 giá trị lỗi thật của khoang Reference (gh21/z1): CO2 −499 ppm × 2 và độ ẩm −14,3 / −19,7 / −22,2 % → gắn out_of_range, Q4 mở 4 cảnh báo ngoài dải. 1.202.236 + 5 = 1.202.241 → 0 mất.
- Máy chủ tạm dừng (ngủ) 6 lần, tổng 36.571 s, dài nhất 4,4 giờ: MQTT tự nối lại, bộ phát dời mốc thời gian thay vì xả dồn, không mất bản ghi, không sinh cảnh báo mất tín hiệu giả.
- 2.291 lần mở cảnh báo: vượt ngưỡng 1.493 (độ ẩm không khí 732, độ ẩm giá thể 384) vì ngưỡng catalog đặt cho trồng trên đất; cảm biến kẹt 545 (pH 324, EC 187) vì pH nước thoát chỉ đổi khi tưới; mất tín hiệu 249, trong đó 219 trùng khoảng trống có thật trong file gốc và 30 lúc dừng replay.
Số liệu gốc: artifacts/replay/agc2019-20261213/.
""")
        for i, (v, u, lab, sub, col) in enumerate([
            ("1,2", " triệu", "Bản tin đã phát", "45,5 giờ, 6 khoang nhà kính", NAVY),
            ("0", " mất", "Bản ghi thất thoát", "Phát = hợp lệ + 5 lỗi thật", TEAL),
            ("6", " lần", "Máy chủ tạm dừng", "Tự nối lại, không mất dữ liệu", NAVY),
        ]):
            stat(s, ML, 1.55 + i * 1.68, 3.73, 1.5, v, u, lab, sub, color=col, value_size=32)
        rx, rw = ML + 3.73 + 0.4, CW - 3.73 - 0.4
        text(s, rx, 1.5, rw, 0.35, "ĐỐI CHIẾU SAU KHI DỪNG", size=13, bold=True, color=SLATE_500)
        table(s, rx, 1.9, [rw - 1.8, 1.8], ["CHẶNG", "SỐ BẢN"], [
            ["Bộ phát đã gửi qua MQTT", "1.202.241"],
            ["Cassandra: bản ghi hợp lệ", "1.202.236"],
            ["Gắn nhãn ngoài dải (CO2 −499 ppm, độ ẩm âm)", "5"],
            [("Thất thoát", {"bold": True}), ("0", {"color": TEAL, "bold": True})],
        ], row_h=0.46, header_h=0.42, size=15, aligns=["l", "r"])
        text(s, rx, 4.42, rw, 0.35, "2.291 LẦN MỞ CẢNH BÁO", size=13, bold=True, color=SLATE_500)
        bar_rows(s, rx, 4.78, [
            ("Vượt ngưỡng", "", 1493, "1.493", NAVY),
            ("Cảm biến kẹt", "", 545, "545", NAVY),
            ("Mất tín hiệu", "", 249, "249", NAVY),
            ("Ngoài dải", "", 4, "4", TEAL),
        ], label_w=2.3, bar_max_w=3.9, row_h=0.36, vmax=1493, label_size=15, value_size=15, bar_h=0.22,
            value_w=1.2)
        text(s, rx, 6.32, rw, 0.45, [[("Cần chỉnh ngưỡng: ", {"bold": True, "color": NAVY}),
                                      "danh mục đặt cho đất trồng, nhà kính Hà Lan dùng rockwool."]],
             anchor="m", size=14, color=SLATE_600)

        # ---- Tài nguyên ----
        s = content_slide(prs, 2, "Chạy trọn trên một máy 16 GiB, đỉnh 7,9 GiB", """
Đo bằng scripts/resource_study.py (artifacts/resources/20261208-164500-res):
- Idle 10 phút: 5,19 GiB (15 container).
- Demo 30 phút: đỉnh 7,87 GiB (p95 7,19 GiB), E2E p95 = 7,79 s, lag = 0, 0 OOM, 0 restart.
- spark_streaming đạt 3.058 / 3.072 MiB (99,5% giới hạn) → đã nâng 3g → 4g, spark_bronze 1,5g → 2g và giới hạn log Docker 3×10 MB (tổng budget 11,5 GiB).
""")
        text(s, ML, 1.5, 8.0, 0.35, "RAM đỉnh theo dịch vụ (MiB)", size=14, color=SLATE_600)
        svc = [("spark_streaming", 1981, 3058), ("cassandra", 1332, 1402), ("spark_bronze", 563, 1189),
               ("spark_batch", 240, 865), ("kafka", 452, 749), ("hdfs datanode", 252, 340),
               ("hdfs namenode", 274, 330)]
        column_chart(s, ML - 0.1, 1.85, 8.1, 4.85, [n for n, _, _ in svc], [
            ("Khi chưa có tải", tuple(v for _, v, _ in svc)),
            ("Demo 30 phút", tuple(v for _, _, v in svc)),
        ], colors=[SLATE_300, NAVY], labels=[None, [vn(v) for _, _, v in svc]],
            label_colors=[None, NAVY], horizontal=True, legend=True, vmax=3700, gap=45, overlap=-5,
            cat_size=14, label_size=14)
        for i, (v, u, lab, sub, col) in enumerate([
            ("5,2", " GiB", "RAM khi chưa có tải", "15 container đang chạy", NAVY),
            ("7,9", " GiB", "Đỉnh khi demo 30 phút", "p95 là 7,2 GiB", NAVY),
            ("0", " OOM", "Không tràn bộ nhớ", "Lag Kafka = 0 suốt 30 phút", TEAL),
        ]):
            stat(s, 9.0, 1.85 + i * 1.68, 3.73, 1.5, v, u, lab, sub, color=col, value_size=32)

        # ---- B2 tương quan ----
        s = content_slide(prs, 2, "B2 · Tương quan phản ánh đúng vật lý nhà kính", """
Ma trận tương quan Pearson 10×10, n = 696 giờ (dữ liệu đến 08/12), tính bằng Spark trên tầng Gold.
- Vi khí hậu: Nhiệt độ ↔ Độ ẩm KK (−0,999), Ánh sáng ↔ CO2 (−0,988), Nhiệt độ ↔ Nhiệt độ đất (+0,971).
- Thủy lực dùng chung nhà kính: Mực nước bồn ↔ Lưu lượng (−0,322) phản ánh sụt mực nước khi tưới.
Các biến đất (độ ẩm, pH, EC) gần như độc lập với vi khí hậu — đúng với mô hình mô phỏng.
""")
        labels = ["Nhiệt độ KK", "Độ ẩm KK", "Ánh sáng", "CO2", "Nhiệt độ đất", "Độ ẩm đất", "pH đất",
                  "EC đất", "Mực nước bồn", "Lưu lượng"]
        corr = [
            [1.00, -1.00, 0.96, -0.97, 0.97, -0.12, 0.01, 0.07, 0.09, 0.02],
            [-1.00, 1.00, -0.96, 0.97, -0.98, 0.13, -0.01, -0.07, -0.08, -0.02],
            [0.96, -0.96, 1.00, -0.99, 0.91, -0.15, 0.03, -0.00, 0.10, 0.02],
            [-0.97, 0.97, -0.99, 1.00, -0.95, 0.17, -0.02, 0.00, -0.07, -0.04],
            [0.97, -0.98, 0.91, -0.95, 1.00, -0.13, -0.00, 0.06, 0.05, 0.04],
            [-0.12, 0.13, -0.15, 0.17, -0.13, 1.00, 0.10, -0.23, 0.10, -0.02],
            [0.01, -0.01, 0.03, -0.02, -0.00, 0.10, 1.00, 0.09, -0.00, 0.03],
            [0.07, -0.07, -0.00, 0.00, 0.06, -0.23, 0.09, 1.00, -0.02, 0.08],
            [0.09, -0.08, 0.10, -0.07, 0.05, 0.10, -0.00, -0.02, 1.00, -0.32],
            [0.02, -0.02, 0.02, -0.04, 0.04, -0.02, 0.03, 0.08, -0.32, 1.00],
        ]
        heatmap(s, ML, 1.5, labels, corr)
        text(s, ML, 6.33, 6.9, 0.4, [[("■ ", {"color": NAVY}), "nghịch biến     ",
                                      ("■ ", {"color": TEAL}), "đồng biến     Pearson trên 696 giờ dữ liệu"]],
             size=13, color=SLATE_500)
        text(s, 7.75, 1.5, 4.98, 0.4, "CÁC CẶP NỔI BẬT", size=13, bold=True, color=TEAL)
        pairs = [
            ("−0,999", NAVY, "Nhiệt độ ↔ Độ ẩm không khí", "Không khí nóng lên, độ ẩm tương đối giảm"),
            ("−0,988", NAVY, "Ánh sáng ↔ CO2", "Quang hợp ban ngày tiêu thụ CO2"),
            ("+0,971", TEAL, "Nhiệt độ ↔ Nhiệt độ đất", "Đất ấm lên theo không khí"),
            ("−0,322", NAVY, "Mực nước bồn ↔ Lưu lượng", "Bồn sụt xuống khi bơm tưới"),
        ]
        for i, (v, col, lab, why) in enumerate(pairs):
            y = 1.95 + i * 1.2
            text(s, 7.75, y, 1.75, 1.0, v, anchor="m", size=28, bold=True, color=col)
            text(s, 9.6, y, 3.13, 1.0, [{"runs": lab, "size": 16, "bold": True, "color": INK, "after": 2},
                                        {"runs": why, "size": 14, "color": SLATE_600}], anchor="m")

        # ---- B2 bất thường ----
        s = content_slide(prs, 2, "B2 · zscore_local bắt 98% lỗi, K-Means gần như bỏ sót", """
Đối chiếu với nhãn ground truth của bộ chèn lỗi:
- zscore_local (demo 08/12): Precision 98,23%, Recall 98,48%, F1 98,35% (388/394 spike).
- zscore_local trên bf-14d (14 ngày, 20 triệu bản tin): Precision 99,7%, Recall 99,8% — bắt 18.229/18.274 spike.
- zscore_level (08/12): Precision 89,29%, Recall 99,49%, F1 94,12% (ngày 06/12 chỉ đạt F1 60,61%).
- Q4 out_of_range (06 & 08/12): 100% / 100% (49/49 và 60/60).
- K-Means gộp 1 giờ trên bf-14d (502 mẫu): Precision 14,0%, Recall 1,2% (F1 ≈ 2,2%).
""")
        text(s, ML, 1.5, 7.5, 0.35, "F1-score so với nhãn đúng (%)", size=14, color=SLATE_600)
        bar_rows(s, ML, 1.9, [
            ("zscore_local", "Demo ngày 08/12", 98.35, "98,4%", TEAL),
            ("zscore_local", "14 ngày, 20 triệu bản tin", 99.75, "99,7%", TEAL),
            ("zscore_level", "Demo ngày 08/12", 94.12, "94,1%", SLATE_400),
            ("Luật ngoài dải (Q4)", "Ngày 06 và 08/12", 100.0, "100%", SLATE_400),
            ("K-Means theo giờ", "14 ngày", 2.2, "2,2%", RED),
        ], label_w=3.1, bar_max_w=3.1, row_h=0.95, vmax=100)
        box(s, 8.6, 1.9, 4.13, 4.75)
        text(s, 8.9, 2.15, 3.55, 4.3, [
            {"runs": "Vì sao zscore_local tốt", "size": 17, "bold": True, "color": TEAL, "after": 4},
            {"runs": "So mỗi điểm với các điểm lân cận hai phía, nên không báo động giả theo chu kỳ ngày–đêm.",
             "size": 15, "color": INK, "after": 24},
            {"runs": "Vì sao K-Means kém", "size": 17, "bold": True, "color": RED, "after": 4},
            {"runs": "Gộp trung bình theo giờ làm trơn mất các lỗi chỉ kéo dài 3–15 phút.", "size": 15,
             "color": INK},
        ], anchor="m")

        # ---- B3 dự báo ----
        s = content_slide(prs, 2, "B3 · GBT bắt kịp độ ẩm đất ngay khi bắt đầu tưới", """
Một chu kỳ tưới trong tập test (zone gh03/z1, ngày 26/10). Vùng xanh nhạt là cửa sổ có tưới.
- Persistence (giữ nguyên giá trị hiện tại) và hồi quy tuyến tính trễ ~30 phút so với thực tế.
- GBT bám sát đường thực tế trong cửa sổ tưới: RMSE khi tưới 6,70 so với 16,42 (persistence) và 13,54 (hồi quy tuyến tính).
""")
        picture(s, img["b3"], ML, 1.45, w=CW)
        text(s, ML, 6.33, CW, 0.4, [[("Đường đen: thực tế · xanh: GBT. ", {"bold": True, "color": INK}),
                                     "Persistence và hồi quy tuyến tính trễ khoảng 30 phút; GBT phản ứng ngay khi bơm bật."]],
             size=15, color=SLATE_600)

        # ---- B3 so sánh mô hình ----
        s = content_slide(prs, 2, "B3 · GBT giảm 53% sai số so với đường cơ sở", """
Tập test: n = 20.232 mẫu (6 ngày cuối của bf-30d); cửa sổ có tưới n = 333.
- Persistence: RMSE 2,128 / R² 0,941; có tưới 16,422.
- Linear Regression: 1,768 / 0,960; có tưới 13,538.
- Random Forest: 1,016 / 0,987; có tưới 6,720.
- GBT (50 cây, depth 4): 0,992 / 0,987; có tưới 6,703.
Vì sao GBT tốt: tín hiệu tưới co2 (16,39%) và pump_fraction_5m (13,14%) cùng các đặc trưng lag; học phần dư Δθ = θ(t+30m) − θ(t) (MAE khi không tưới 0,214 → 0,111); chia tuần tự 19/5/6 ngày, purge 504 mẫu mỗi biên (ADR-0012).
Lưu ý: cần thẩm định lại trên dữ liệu đất thực địa trước khi dùng để tự động tưới.
""")
        models = ["Persistence", "Linear Reg.", "Random Forest", "GBT"]
        grey3 = [SLATE_300, SLATE_300, SLATE_300, TEAL]
        lab3 = [SLATE_600, SLATE_600, SLATE_600, TEAL]
        text(s, ML, 1.5, 5.9, 0.35, "RMSE trên toàn tập test (n = 20.232)", size=14, color=SLATE_600)
        column_chart(s, ML - 0.1, 1.85, 6.0, 3.3, models, [("RMSE", (2.128, 1.768, 1.016, 0.992))],
                     colors=[grey3], labels=[["2,13", "1,77", "1,02", "0,99"]], label_colors=[lab3],
                     vmax=2.5, gap=60)
        text(s, 6.83, 1.5, 5.9, 0.35, "RMSE khi đang tưới (n = 333)", size=14, color=SLATE_600)
        column_chart(s, 6.73, 1.85, 6.0, 3.3, models, [("RMSE", (16.422, 13.538, 6.720, 6.703))],
                     colors=[grey3], labels=[["16,42", "13,54", "6,72", "6,70"]], label_colors=[lab3],
                     vmax=19.5, gap=60)
        reasons = [
            ("Biết khi nào đang tưới", "CO2 (16,4%) và tỷ lệ bơm 5 phút (13,1%) là hai đặc trưng quan trọng nhất."),
            ("Học phần thay đổi Δθ", "Dự báo θ(t+30') − θ(t) thay vì giá trị tuyệt đối; sai số lúc không tưới giảm một nửa."),
            ("Không rò rỉ tương lai", "Chia theo thời gian 19/5/6 ngày, bỏ 504 mẫu ở mỗi ranh giới."),
        ]
        for i, (head, body) in enumerate(reasons):
            x = ML + i * 4.14
            circle(s, x + 0.22, 5.62, 0.44, str(i + 1), size=15)
            text(s, x + 0.6, 5.42, 3.3, 1.35, [{"runs": head, "size": 17, "bold": True, "color": NAVY, "after": 4},
                                               {"runs": body, "size": 14, "color": SLATE_600}])

        # =================================================================
        # PHẦN 04 — DEMO & KẾT LUẬN
        # =================================================================
        divider(prs, 3, "Giao diện chạy thật, kịch bản demo trực tiếp, đối chiếu với mục tiêu "
                        "ban đầu và hướng phát triển.", """
Phần 4: demo giao diện, kịch bản demo trực tiếp, bảng đối chiếu mục tiêu – kết quả, hạn chế và hướng phát triển.
""")

        # ---- Giao diện ----
        s = content_slide(prs, 3, "Giao diện giám sát và điều khiển theo thời gian thực", """
- Trái: trang chi tiết zone gh01/z1 — 10 thẻ cảm biến đọc từ Redis (Spark Q5), biểu đồ lịch sử từ Cassandra, điều khiển bơm theo quyền (đang giữ quyền thủ công).
- Phải trên: danh sách cảnh báo realtime do Spark Q4 mở / đóng tự động.
- Phải dưới: sức khỏe pipeline — tốc độ vào 15,4 bản/s, độ trễ p95 7,7 s, tồn Kafka 0.
""")
        _, zw, zh = picture(s, img["zone"], ML, 1.5, h=4.75)
        text(s, ML, 1.5 + zh + 0.12, zw, 0.4, "Chi tiết zone: số đo tức thời, lịch sử và điều khiển bơm",
             size=14, color=SLATE_600)
        rx = ML + zw + 0.35
        rw = ML + CW - rx
        _, aw, ah = picture(s, img["alerts"], rx, 1.5, w=rw)
        text(s, rx, 1.5 + ah + 0.1, rw, 0.35, "Cảnh báo mở và đóng tự động từ Spark", size=14, color=SLATE_600)
        hy = 1.5 + ah + 0.62
        _, hw, hh = picture(s, img["health"], rx, hy, w=rw)
        text(s, rx, hy + hh + 0.1, rw, 0.35, "Sức khỏe pipeline: tốc độ vào, độ trễ, tồn Kafka", size=14,
             color=SLATE_600)

        # ---- Kịch bản demo ----
        s = content_slide(prs, 3, "Kịch bản demo trực tiếp · 14 phút", """
Chuẩn bị: stack 16 container chạy ≥ 10 phút, simulator 3×4, một tài khoản admin và một tài khoản user thường.
1. Kiểm tra sức khỏe (2 phút): make doctor (0 FAIL), pipeline metrics lag = 0.
2. Giám sát (3 phút): 12 zone + 10 thẻ cảm biến, biểu đồ 1h/6h/24h.
3. Tiêm lỗi (3 phút): spike → cảnh báo mở sau ~8,2 s; dropout tự đóng sau ~46,6 s.
4. Bơm RBAC (3 phút): HTTP 202 + Idempotency-Key; user thường bị chặn 403.
5. Lake/Batch (3 phút): verify-bronze 0 lệch; make batch-status.
""")
        demo = [
            ("Kiểm tra sức khỏe", "2 phút", ["make doctor: 0 lỗi", "Độ trễ pipeline, tồn Kafka = 0"]),
            ("Giám sát realtime", "3 phút", ["Tổng quan 12 zone", "Biểu đồ 1h / 6h / 24h"]),
            ("Tiêm lỗi", "3 phút", ["Spike → cảnh báo ~8 s", "Mất tín hiệu → tự đóng ~47 s"]),
            ("Điều khiển bơm", "3 phút", ["Lệnh trả 202 kèm Idempotency-Key", "Tài khoản thường bị chặn (403)"]),
            ("Lake & batch", "3 phút", ["Đối soát Bronze: 0 lệch", "Trạng thái batch B0–B3"]),
        ]
        node_y = 2.15
        connector(s, ML + 0.3, node_y, ML + 4 * 2.458 + 0.3, node_y, color=SLATE_300, width=2, arrow=False)
        for i, (head, dur, items) in enumerate(demo):
            x = ML + i * 2.458
            circle(s, x + 0.3, node_y, 0.6, str(i + 1), size=18)
            text(s, x, 2.75, 2.3, 3.3, [
                {"runs": head, "size": 18, "bold": True, "color": NAVY, "after": 2},
                {"runs": dur, "size": 15, "bold": True, "color": TEAL, "after": 14},
                *[{"runs": it, "size": 15, "color": SLATE_600, "after": 10} for it in items],
            ])
        box(s, ML, 5.75, CW, 0.9, fill=PANEL)
        text(s, ML + 0.3, 5.75, CW - 0.6, 0.9, [[("Chuẩn bị trước: ", {"bold": True, "color": NAVY}),
                                                 "stack 16 container chạy ≥ 10 phút, bộ mô phỏng 3 × 4, "
                                                 "tài khoản quản trị và tài khoản thường."]],
             anchor="m", size=15, color=INK)

        # ---- Đối chiếu mục tiêu ----
        s = content_slide(prs, 3, "Đối chiếu mục tiêu: đạt 6 trên 7 chỉ tiêu", """
- Thông lượng: mục tiêu ≥ 5.000 msg/s; đạt 1.994,72 msg/s ổn định 15 phút (~40%); nghẽn ở bộ phát MQTT ở 2.973 msg/s → chưa đạt.
- Độ trễ E2E p95: 7,08 s ở bài đo chuẩn hóa E2 (trigger 5 s); ở tải 1.995 msg/s đạt 6,93 s.
- Truy vấn API lịch sử 1 giờ: p95 17,84 ms (lượt ấm), trung vị 15,84 ms.
- Toàn vẹn: Kafka = Bronze (1.424.172), Silver = Cassandra (1.419.207). Trên dữ liệu thật AGC 2019: 1.202.241 bản tin phát = 1.202.236 hợp lệ + 5 ngoài dải, 0 mất.
- Phục hồi: 40,62 s sau dừng đột ngột Spark (E5/F3); 11/11 kịch bản chịu lỗi PASS.
- Tài nguyên: đỉnh 7,87 GiB ở tải mặc định, 0 OOM.
- B2 zscore_local F1 98,35%; B3 GBT giảm 53,4% RMSE tổng (59,2% lúc tưới).
""")
        ok_c = ("✓  Đạt", {"color": TEAL, "bold": True})
        table(s, ML, 1.5, [3.35, 2.5, 4.48, 1.8], ["CHỈ TIÊU", "MỤC TIÊU", "KẾT QUẢ ĐO", "ĐÁNH GIÁ"], [
            ["Thông lượng bền vững", "≥ 5.000 msg/s", "1.995 msg/s trong 15 phút", ("✗  Chưa đạt", {"color": RED, "bold": True})],
            ["Độ trễ đầu–cuối p95", "≤ 10 s", "7,1 s (trigger 5 s)", ok_c],
            ["Truy vấn lịch sử 1 giờ p95", "< 50 ms", "17,8 ms (trung vị 15,8 ms)", ok_c],
            ["Toàn vẹn dữ liệu", "0 bản ghi mất", "Kafka = Bronze, Silver = Cassandra", ok_c],
            ["Phục hồi sự cố", "< 60 s", "40,6 s; 11/11 kịch bản chịu lỗi", ok_c],
            ["Tài nguyên", "16 GiB, 0 OOM", "Đỉnh 7,9 GiB, 0 OOM", ok_c],
            ["Chất lượng phân tích", "F1 cao; vượt baseline", "B2 F1 98,4%; B3 RMSE −53,4%", ok_c],
        ], row_h=0.6, header_h=0.5, size=15)
        text(s, ML, 6.38, CW, 0.4, [[("Thông lượng: ", {"bold": True, "color": RED}),
                                     "giới hạn nằm ở bộ phát MQTT Python một tiến trình, không phải ở Spark (xem E1)."]],
             size=15, color=SLATE_600)

        # ---- Hạn chế & hướng phát triển ----
        s = content_slide(prs, 3, "Hạn chế và hướng phát triển", """
- Tải 5.000 msg/s: simulator Python QoS 1 bão hòa ở ~2.973 msg/s → chuyển multi-worker hoặc loadgen Go/C, tách Q4 khỏi Q2/Q3/Q5.
- Dữ liệu thực & phục vụ ML: AGC 2019 mới phát 88/166 ngày và chỉ dùng kiểm chứng toàn vẹn, cảnh báo; ngưỡng cảnh báo của catalog chưa hợp rockwool; Intel Lab chưa đánh giá trên stack đầy đủ; dự báo B3 chưa ghi vào bảng forecast để hiển thị. Mô hình B3 cần thẩm định trên dữ liệu đất thực địa trước khi tự động tưới.
- Bảo mật nội bộ: chưa bật TLS/SASL cho Kafka & Mosquitto; chưa có producer cho iot.sensor.deadletter.
- Đa nút: hiện RF = 1 trên một host → cụm 3 nút (RF = 3), thử nghiệm trên cloud.
""")
        text(s, ML, 1.5, 5.6, 0.35, "HẠN CHẾ HIỆN TẠI", size=13, bold=True, color=RED)
        text(s, 7.05, 1.5, 5.68, 0.35, "HƯỚNG PHÁT TRIỂN", size=13, bold=True, color=TEAL)
        limits = [
            ("Tải trần ~3.000 msg/s do bộ phát MQTT Python một tiến trình",
             "Bộ phát đa tiến trình hoặc viết bằng Go; tách luật cảnh báo thành ứng dụng riêng"),
            ("AGC 2019 mới phát 88/166 ngày; ngưỡng cảnh báo chưa hợp rockwool; B3 chưa phục vụ realtime",
             "Phát trọn vụ, đặt ngưỡng riêng theo nhà kính; ghi dự báo B3 lên web"),
            ("Kafka và Mosquitto chưa bật TLS/SASL; chưa dùng topic deadletter",
             "Bật TLS/SASL nội bộ; đẩy bản ghi lỗi vào deadletter để xử lý lại"),
            ("Chạy trên một máy, hệ số nhân bản RF = 1",
             "Cụm 3 nút (RF = 3) và thử nghiệm trên cloud"),
        ]
        for i, (lim, nxt) in enumerate(limits):
            y = 1.95 + i * 1.18
            text(s, ML, y, 5.75, 1.18, lim, anchor="m", size=17, color=INK)
            connector(s, 6.5, y + 0.59, 6.85, y + 0.59, color=SLATE_400)
            text(s, 7.05, y, 5.68, 1.18, nxt, anchor="m", size=17, color=INK)
            if i < len(limits) - 1:
                connector(s, ML, y + 1.18, ML + CW, y + 1.18, color=SLATE_200, width=0.75, arrow=False)

        # =================================================================
        # CẢM ƠN
        # =================================================================
        s = dark_slide(prs)
        text(s, 0.8, 1.9, 11.7, 1.6, ["Cảm ơn thầy cô và các bạn", "đã lắng nghe"], size=44, bold=True,
             color=WHITE, spacing=1.1)
        text(s, 0.8, 3.65, 11.7, 0.6, "Hỏi & đáp", size=26, color=TEAL_ON_DARK)
        progress(s, 5.45, 3, done_all=True)
        add_notes(s, "Mời hội đồng đặt câu hỏi. Có thể mở lại demo trực tiếp nếu cần minh họa.")

        # Số trang cho slide nội dung (bỏ bìa, slide chuyển phần và trang cảm ơn)
        for idx, slide in enumerate(prs.slides, start=1):
            if getattr(slide, "_page_number", False):
                text(slide, ML + CW - 1.5, 7.0, 1.5, 0.3, str(idx), anchor="m", size=11, color=SLATE_500,
                     align="r")

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(OUT_PATH))
    print(f"Đã tạo {OUT_PATH} ({len(prs.slides)} slide)")


def verify_layout():
    """Kiểm tra nhanh: không shape nào tràn khung 13.333 x 7.5 in; mọi slide trừ bìa có notes."""
    prs = Presentation(str(OUT_PATH))
    max_w, max_h = int(SLIDE_W), int(SLIDE_H)
    for idx, slide in enumerate(prs.slides, start=1):
        for sh in slide.shapes:
            assert sh.left >= -1000 and sh.top >= -1000, f"Slide {idx}: shape negative pos {sh.left}, {sh.top}"
            assert sh.left + sh.width <= max_w + 5000, (
                f"Slide {idx}: shape overflows right ({(sh.left + sh.width) / 914400:.2f} in)"
            )
            assert sh.top + sh.height <= max_h + 5000, (
                f"Slide {idx}: shape overflows bottom ({(sh.top + sh.height) / 914400:.2f} in)"
            )
        if idx > 1:
            assert slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip(), (
                f"Slide {idx}: thiếu speaker notes"
            )
    print(f"Kiểm tra hình học {len(prs.slides)} slide: OK (không tràn lề, đủ speaker notes).")


if __name__ == "__main__":
    build_presentation()
    verify_layout()
