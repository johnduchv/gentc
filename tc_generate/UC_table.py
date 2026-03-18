"""
PDF Table Detector + Smart Textual Separator
- Detect tables with Camelot (try lattice then stream)
- Merge tables chỉ khi KHÔNG có ngăn cách bằng TEXT hợp lệ giữa chúng
- TEXT separator:
    + Có chữ cái (kể cả tiếng Việt) hoặc khớp heading dạng "1.2.3 Title"
    + Không phải chỉ là số trang (1–3 chữ số) ở header/footer
    + Không nằm trong dải mép trên/dưới (header/footer bands)
- Xuất CSV/Excel/JSON theo group
"""

from __future__ import annotations

import os
import re
import csv
from typing import List, Dict, Tuple, Any, Optional

import camelot
import pandas as pd
import pdfplumber


# =========================
# Helpers (textual check)
# =========================

VI_LETTER_PATTERN = re.compile(r"[A-Za-zÀ-ỹ]", re.UNICODE)
# HEADING_PATTERN = re.compile(
#     r"^\s*\d+(?:\.\d+)+\s+\S+", re.UNICODE
# )  # 3.4.7 Speedtotext
HEADING_PATTERN = re.compile(
    r"^\s*\d+(?:\.\d+)+(?:[.)])?\s+\S+", re.UNICODE
)  # 3.4.5 Speed... and 3.4.5. Speed...

TABLE_CAPTION_KEYWORD_PATTERN = re.compile(r"\bB[ảàa]ng", re.IGNORECASE | re.UNICODE)



def _group_words_into_lines(words: List[dict], y_bucket: float = 3.0) -> List[str]:
    """
    Gom các word (pdfplumber.extract_words) thành dòng theo gần-đúng toạ độ y.
    Trả về list các chuỗi theo thứ tự từ trên xuống.
    """
    if not words:
        return []

    # bucket theo y (top) để gom dòng
    buckets: Dict[int, List[dict]] = {}
    for w in words:
        k = round(w.get("top", 0.0) / y_bucket)
        buckets.setdefault(k, []).append(w)

    lines: List[str] = []
    for k in sorted(buckets.keys()):
        row = sorted(buckets[k], key=lambda x: x.get("x0", 0.0))
        txt = " ".join(w.get("text", "") for w in row).strip()
        if txt:
            lines.append(txt)
    return lines

def _group_words_into_line_objs(
    words: List[dict], y_bucket: float = 3.0
) -> List[Dict[str, Any]]:
    """
    Giống _group_words_into_lines nhưng giữ lại bbox cho từng dòng.
    Mỗi phần tử: {"text", "x0", "x1", "top", "bottom"} theo thứ tự từ trên xuống.
    """
    if not words:
        return []

    buckets: Dict[int, List[dict]] = {}
    for w in words:
        k = round(w.get("top", 0.0) / y_bucket)
        buckets.setdefault(k, []).append(w)

    lines: List[Dict[str, Any]] = []
    for k in sorted(buckets.keys()):
        row = sorted(buckets[k], key=lambda x: x.get("x0", 0.0))
        text = " ".join(w.get("text", "") for w in row).strip()
        if not text:
            continue
        x0 = min(w.get("x0", 0.0) for w in row)
        x1 = max(w.get("x1", 0.0) for w in row)
        top = min(w.get("top", 0.0) for w in row)
        bottom = max(w.get("bottom", 0.0) for w in row)
        lines.append(
            {"text": text, "x0": x0, "x1": x1, "top": top, "bottom": bottom}
        )

    return lines



def _only_page_number(lines: List[str]) -> bool:
    """
    True nếu toàn bộ text chỉ là 1 token số (1–3 chữ số) => số trang.
    """
    if not lines:
        return False
    s = " ".join(lines).strip()
    return bool(re.fullmatch(r"\d{1,3}", s))


def _looks_like_heading(line: str) -> bool:
    """
    Heading dạng "1.2.3 Title" hoặc có chữ cái.
    """
    if HEADING_PATTERN.match(line):
        return True
    # có ít nhất 1 ký tự chữ cái (kể cả có dấu)
    return bool(VI_LETTER_PATTERN.search(line))


def _gap_has_textual_separator(
    page,
    bbox: Tuple[float, float, float, float],
    header_band: float,
    footer_band: float,
    ignore_pagenum_len: int = 3,
) -> bool:
    """
    True nếu trong bbox có TEXT được coi là ngăn cách, sau khi:
      - bỏ qua header/footer band
      - bỏ qua "chỉ số trang" (1–3 chữ số)
    """
    # Cắt bỏ phần nằm trong header/footer
    x0, y0, x1, y1 = bbox
    y0_clamped = max(y0, header_band)
    y1_clamped = min(y1, page.height - footer_band)
    if y1_clamped <= y0_clamped:
        return False

    seg = page.within_bbox((x0, y0_clamped, x1, y1_clamped), relative=False)
    words = seg.extract_words(x_tolerance=2, y_tolerance=2, keep_blank_chars=False)
    lines = _group_words_into_lines(words)

    if not lines:
        return False

    # Nếu chỉ là số trang ngắn thì bỏ qua
    joined = " ".join(lines).strip()
    if re.fullmatch(rf"\d{{1,{ignore_pagenum_len}}}", joined):
        return False

    # Nếu có dòng nào giống heading hoặc có chữ cái => xem là ngăn cách
    for ln in lines:
        if _looks_like_heading(ln):
            return True

    # Nếu có bullet/hyphen không thuần số => cũng coi là ngăn cách
    for ln in lines:
        if re.search(r"[•\-–·]", ln) and not re.fullmatch(r"\d{1,3}", ln.strip()):
            return True

    return False


# =========================
# Main Class
# =========================


class PDFTableMerger:
    def __init__(
        self,
        pdf_path: str,
        output_dir: str = "UC_table",
        *,
        min_gap_pt: float = 6.0,
        header_band: float = 40.0,
        footer_band: float = 40.0,
        ignore_pagenum_len: int = 3,
        debug: bool = True,
    ):
        self.pdf_path = os.path.normpath(pdf_path)
        self.output_dir = output_dir
        self.min_gap_pt = float(min_gap_pt)
        self.header_band = float(header_band)
        self.footer_band = float(footer_band)
        self.ignore_pagenum_len = int(ignore_pagenum_len)
        self.debug = bool(debug)

        if not os.path.exists(self.pdf_path):
            raise FileNotFoundError(self.pdf_path)
        os.makedirs(self.output_dir, exist_ok=True)

    # ---------- table detection ----------

    def detect_tables_with_positions(self) -> List[Dict]:
        """
        Dò bảng bằng Camelot. Trả về list dict chứa (page, df, x0,y0,x1,y1, top,bottom).
        """
        print(f" Detecting tables in {self.pdf_path}")
        tables = camelot.read_pdf(self.pdf_path, pages="all", flavor="lattice")
        if len(tables) == 0:
            print("   No tables with lattice → try stream")
            tables = camelot.read_pdf(self.pdf_path, pages="all", flavor="stream")

        table_info: List[Dict] = []
        for i, tb in enumerate(tables):
            x0, y0, x1, y1 = map(float, tb._bbox)  # Camelot coords (origin bottom-left)
            info = {
                "index": i,
                "page": int(tb.page),
                "data": tb.df,
                "camelot_bbox": tb._bbox,
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "top": y1,
                "bottom": y0,
            }
            table_info.append(info)
            if self.debug:
                print(
                    f"   Table {i+1}: page {tb.page}, shape={tb.df.shape}, bbox={tb._bbox}"
                )

        # Sort theo (page asc, top desc) để đúng thứ tự từ trên xuống
        table_info.sort(key=lambda t: (t["page"], -t["top"]))
        return table_info

    # ---------- separator check (TEXT-ONLY) ----------

    def check_text_between_tables(self, t1: Dict, t2: Dict) -> bool:
        """
        True nếu CÓ NGĂN CÁCH bằng TEXT hợp lệ giữa t1 và t2.
        False nếu không có (=> nên merge).
        """
        with pdfplumber.open(self.pdf_path) as pdf:
            p1, p2 = int(t1["page"]), int(t2["page"])

            # Cùng trang
            if p1 == p2:
                page = pdf.pages[p1 - 1]
                ph = page.height

                # đổi Camelot → pdfplumber (y gốc top)
                gap_top = ph - t1["bottom"]
                gap_bottom = ph - t2["top"]
                if gap_bottom < gap_top:
                    gap_top, gap_bottom = gap_bottom, gap_top

                # Gap quá nhỏ -> coi như liên tục
                if (gap_bottom - gap_top) <= self.min_gap_pt:
                    if self.debug:
                        print("    gap too small → continuous")
                    return False

                between_bbox = (
                    min(t1["x0"], t2["x0"]),
                    gap_top,
                    max(t1["x1"], t2["x1"]),
                    gap_bottom,
                )

                has_sep = _gap_has_textual_separator(
                    page,
                    between_bbox,
                    self.header_band,
                    self.footer_band,
                    self.ignore_pagenum_len,
                )
                if self.debug:
                    print(f"    same-page gap -> textual-sep={has_sep}")
                return has_sep

            # Hai trang LIÊN TIẾP
            if p2 - p1 == 1:
                pg1 = pdf.pages[p1 - 1]
                pg2 = pdf.pages[p2 - 1]

                # Cuối trang 1 (vùng tránh footer)
                ph1 = pg1.height
                box1 = (
                    0,
                    self.header_band,  # không cần full trang, chỉ tránh header
                    pg1.width,
                    max(self.header_band, ph1 - self.footer_band),
                )
                # nhưng ta chỉ muốn “vùng giữa t1.bottom → footer_band”
                top1 = max(self.header_band, ph1 - t1["bottom"])
                bot1 = max(self.header_band, ph1 - self.footer_band)
                if bot1 > top1:
                    has1 = _gap_has_textual_separator(
                        pg1,
                        (0, top1, pg1.width, bot1),
                        self.header_band,
                        self.footer_band,
                        self.ignore_pagenum_len,
                    )
                else:
                    has1 = False

                # Đầu trang 2 (tránh header)
                ph2 = pg2.height
                top2 = self.header_band
                # đến trước đỉnh bảng 2
                t2_top_pp = ph2 - t2["top"]
                bot2 = min(t2_top_pp, ph2 - self.footer_band)
                if bot2 > top2:
                    has2 = _gap_has_textual_separator(
                        pg2,
                        (0, top2, pg2.width, bot2),
                        self.header_band,
                        self.footer_band,
                        self.ignore_pagenum_len,
                    )
                else:
                    has2 = False

                has_sep = bool(has1 or has2)
                if self.debug:
                    print(
                        f"    consecutive pages -> end(p{p1})={has1}, start(p{p2})={has2} => {has_sep}"
                    )
                return has_sep

            # Trang không liên tiếp → chắc chắn tách
            if self.debug:
                print("    non-consecutive pages → separate")
            return True

    # ---------- grouping & exports ----------

    def group_tables(self, tables: List[Dict]) -> List[List[Dict]]:
        """
        Nhóm các bảng lại: merge nếu KHÔNG có ngăn cách bằng text.
        """
        if not tables:
            return []

        groups: List[List[Dict]] = []
        current: List[Dict] = [tables[0]]

        for i in range(1, len(tables)):
            prev_t = current[-1]
            curr_t = tables[i]

            if self.debug:
                print(
                    f"\nChecking T{prev_t['index']+1}@p{prev_t['page']}  →  T{curr_t['index']+1}@p{curr_t['page']}"
                )

            has_text_sep = self.check_text_between_tables(prev_t, curr_t)

            if has_text_sep:
                if self.debug:
                    print("    separator FOUND → split group")
                groups.append(current)
                current = [curr_t]
            else:
                if self.debug:
                    print("    no separator → MERGE")
                current.append(curr_t)

        groups.append(current)
        return groups

    def merge_table_group(self, table_group: List[Dict]) -> pd.DataFrame:
        if len(table_group) == 1:
            return table_group[0]["data"]
        return pd.concat([t["data"] for t in table_group], ignore_index=True)

    
    def detect_table_captions(self, groups: List[List[Dict]]) -> Tuple[List[str], List[Optional[Dict[str, Any]]]]:
        """
        Tìm mô tả bảng (caption) cho từng group dựa trên dòng text gần bảng.
        - Ưu tiên dòng có từ khoá "Bảng"/"Bang".
        - Nếu không có, chấp nhận dòng dạng "3.4.7 Speedtotext" (HEADING_PATTERN).
        - Với group gồm nhiều bảng (đã merge), caption có thể:
            + Nằm phía trên bảng đầu tiên (trang đầu group)
            + Hoặc phía dưới bảng cuối cùng (trang cuối group)
        - Nới lỏng tối đa: không loại bỏ dòng dù "dính" vào bbox bảng; luôn
          gán về phía mép gần nhất (trên/dưới) và dùng khoảng cách để chọn.
        Trả về:
            captions: list các chuỗi caption (có thể rỗng)
            caption_bboxes: list cùng chiều, mỗi phần tử là dict bbox của caption
                {"page": int, "x0": float, "x1": float, "top": float, "bottom": float}
                hoặc None nếu không có caption.
        """
        captions: List[str] = ["" for _ in groups]
        caption_bboxes: List[Optional[Dict[str, Any]]] = [None for _ in groups]
        if not groups:
            return captions, caption_bboxes

        import pdfplumber

        with pdfplumber.open(self.pdf_path) as pdf:
            # Cache các line (có bbox) theo trang để không extract nhiều lần
            lines_by_page: Dict[int, List[Dict[str, Any]]] = {}

            def get_lines_for_page(page_num: int) -> List[Dict[str, Any]]:
                if page_num in lines_by_page:
                    return lines_by_page[page_num]
                page = pdf.pages[page_num - 1]
                words = page.extract_words(
                    x_tolerance=1,
                    y_tolerance=1,
                    keep_blank_chars=False,
                )
                lines_by_page[page_num] = _group_words_into_line_objs(words)
                return lines_by_page[page_num]

            caption_direction: Optional[str] = None  # "above" hoặc "below"

            for gi, group in enumerate(groups):
                if not group:
                    continue

                # Trong 1 group, các bảng đã theo thứ tự (page asc, top desc)
                first_tbl = group[0]
                last_tbl = group[-1]

                # Nếu group chỉ có 1 bảng thì first = last
                anchors = [first_tbl] if first_tbl is last_tbl else [first_tbl, last_tbl]

                # phần tử: (priority, distance, direction, line_obj)
                # priority: 0 = có "Bảng/Bang", 1 = chỉ HEADING_PATTERN
                candidates: List[Tuple[int, float, str, Dict[str, Any]]] = []

                for tbl in anchors:
                    page_num = int(tbl["page"])
                    page = pdf.pages[page_num - 1]
                    ph = page.height

                    # toạ độ bảng trong hệ pdfplumber (gốc top-left)
                    table_top = ph - float(tbl["top"])
                    table_bottom = ph - float(tbl["bottom"])
                    if table_bottom < table_top:
                        table_top, table_bottom = table_bottom, table_top

                    for line_obj in get_lines_for_page(page_num):
                        text_line = (line_obj.get("text") or "").strip()
                        if not text_line:
                            continue

                        has_keyword = bool(TABLE_CAPTION_KEYWORD_PATTERN.search(text_line))
                        has_numbered = bool(HEADING_PATTERN.match(text_line))

                        # Không phải dòng caption tiềm năng
                        if not (has_keyword or has_numbered):
                            continue

                        # Ghi nhớ page cho dòng này (phục vụ bbox sau)
                        if "page" not in line_obj:
                            line_obj["page"] = page_num

                        ly_top = float(line_obj.get("top", 0.0))
                        ly_bottom = float(line_obj.get("bottom", 0.0))
                        ly_mid = (ly_top + ly_bottom) / 2.0

                        dist_to_top = abs(ly_mid - table_top)
                        dist_to_bottom = abs(ly_mid - table_bottom)

                        # Phân loại trên/dưới:
                        if ly_mid <= table_top:
                            direction = "above"
                            distance = dist_to_top
                        elif ly_mid >= table_bottom:
                            direction = "below"
                            distance = dist_to_bottom
                        else:
                            # caption bị "ăn" vào dải dọc của bảng → gán về mép gần nhất
                            if dist_to_top <= dist_to_bottom:
                                direction = "above"
                                distance = dist_to_top
                            else:
                                direction = "below"
                                distance = dist_to_bottom

                        priority = 0 if has_keyword else 1
                        candidates.append((priority, distance, direction, line_obj))

                # Không tìm được candidate nào cho group này
                if not candidates:
                    if self.debug:
                        print(f"  [caption] group {gi+1} -> <no candidates>")
                    continue

                # Tách thành 2 phía trên/dưới, sort theo (priority, distance)
                above_candidates = [c for c in candidates if c[2] == "above"]
                below_candidates = [c for c in candidates if c[2] == "below"]
                above_candidates.sort(key=lambda c: (c[0], c[1]))
                below_candidates.sort(key=lambda c: (c[0], c[1]))

                chosen_text = ""
                chosen_line_obj: Optional[Dict[str, Any]] = None

                if caption_direction is None:
                    # Bảng đầu tiên có caption: chọn phía gần hơn, đồng thời "khoá" hướng
                    best_dir: Optional[str] = None
                    best_cand: Optional[Tuple[int, float, str, Dict[str, Any]]] = None

                    if above_candidates:
                        best_dir = "above"
                        best_cand = above_candidates[0]

                    if below_candidates:
                        if best_cand is None:
                            best_dir = "below"
                            best_cand = below_candidates[0]
                        else:
                            # So sánh candidate tốt nhất 2 phía theo (priority, distance)
                            pri_a, dist_a = best_cand[0], best_cand[1]
                            pri_b, dist_b = below_candidates[0][0], below_candidates[0][1]
                            if (pri_b, dist_b) < (pri_a, dist_a):
                                best_dir = "below"
                                best_cand = below_candidates[0]

                    if best_cand is not None and best_dir is not None:
                        caption_direction = best_dir
                        chosen_line_obj = best_cand[3]
                        chosen_text = chosen_line_obj.get("text", "")
                else:
                    # Các group sau dùng chung hướng đã quyết định
                    if caption_direction == "above" and above_candidates:
                        chosen_line_obj = above_candidates[0][3]
                        chosen_text = chosen_line_obj.get("text", "")
                    elif caption_direction == "below" and below_candidates:
                        chosen_line_obj = below_candidates[0][3]
                        chosen_text = chosen_line_obj.get("text", "")

                captions[gi] = chosen_text or ""
                if chosen_line_obj is not None and chosen_text:
                    caption_bboxes[gi] = {
                        "page": int(chosen_line_obj.get("page", anchors[0]["page"])),
                        "x0": float(chosen_line_obj.get("x0", 0.0)),
                        "x1": float(chosen_line_obj.get("x1", 0.0)),
                        "top": float(chosen_line_obj.get("top", 0.0)),
                        "bottom": float(chosen_line_obj.get("bottom", 0.0)),
                    }

                if self.debug:
                    if chosen_text:
                        bbox_info = caption_bboxes[gi]
                        print(
                            f"  [caption] group {gi+1} "
                            f"(dir={caption_direction}) -> {chosen_text} "
                            f"bbox={bbox_info}"
                        )
                    else:
                        print(f"  [caption] group {gi+1} (dir={caption_direction}) -> <none>")

        return captions, caption_bboxes

        import pdfplumber

        with pdfplumber.open(self.pdf_path) as pdf:
            # Cache các line (có bbox) theo trang để không extract nhiều lần
            lines_by_page: Dict[int, List[Dict[str, Any]]] = {}

            def get_lines_for_page(page_num: int) -> List[Dict[str, Any]]:
                if page_num in lines_by_page:
                    return lines_by_page[page_num]
                page = pdf.pages[page_num - 1]
                words = page.extract_words(
                    x_tolerance=1,
                    y_tolerance=1,
                    keep_blank_chars=False,
                )
                lines_by_page[page_num] = _group_words_into_line_objs(words)
                return lines_by_page[page_num]

            caption_direction: Optional[str] = None  # "above" hoặc "below"

            for gi, group in enumerate(groups):
                if not group:
                    continue

                # Trong 1 group, các bảng đã theo thứ tự (page asc, top desc)
                first_tbl = group[0]
                last_tbl = group[-1]

                # Nếu group chỉ có 1 bảng thì first = last
                anchors = [first_tbl] if first_tbl is last_tbl else [first_tbl, last_tbl]

                candidates: List[Tuple[int, float, str, Dict[str, Any]]] = []
                # phần tử: (priority, distance, direction, line_obj)
                # priority: 0 = có "Bảng/Bang", 1 = chỉ HEADING_PATTERN

                for tbl in anchors:
                    page_num = int(tbl["page"])
                    page = pdf.pages[page_num - 1]
                    ph = page.height

                    # toạ độ bảng trong hệ pdfplumber (gốc top-left)
                    table_top = ph - float(tbl["top"])
                    table_bottom = ph - float(tbl["bottom"])
                    if table_bottom < table_top:
                        table_top, table_bottom = table_bottom, table_top

                    for line_obj in get_lines_for_page(page_num):
                        text_line = (line_obj.get("text") or "").strip()
                        if not text_line:
                            continue

                        has_keyword = bool(TABLE_CAPTION_KEYWORD_PATTERN.search(text_line))
                        has_numbered = bool(HEADING_PATTERN.match(text_line))

                        # Không phải dòng caption tiềm năng
                        if not (has_keyword or has_numbered):
                            continue

                        ly_top = float(line_obj.get("top", 0.0))
                        ly_bottom = float(line_obj.get("bottom", 0.0))
                        ly_mid = (ly_top + ly_bottom) / 2.0

                        dist_to_top = abs(ly_mid - table_top)
                        dist_to_bottom = abs(ly_mid - table_bottom)

                        # Phân loại trên/dưới:
                        if ly_mid <= table_top:
                            direction = "above"
                            distance = dist_to_top
                        elif ly_mid >= table_bottom:
                            direction = "below"
                            distance = dist_to_bottom
                        else:
                            # caption bị "ăn" vào dải dọc của bảng → gán về mép gần nhất
                            if dist_to_top <= dist_to_bottom:
                                direction = "above"
                                distance = dist_to_top
                            else:
                                direction = "below"
                                distance = dist_to_bottom

                        priority = 0 if has_keyword else 1
                        candidates.append((priority, distance, direction, line_obj))

                # Không tìm được candidate nào cho group này
                if not candidates:
                    if self.debug:
                        print(f"  [caption] group {gi+1} -> <no candidates>")
                    continue

                # Tách thành 2 phía trên/dưới, sort theo (priority, distance)
                above_candidates = [
                    c for c in candidates if c[2] == "above"
                ]
                below_candidates = [
                    c for c in candidates if c[2] == "below"
                ]
                above_candidates.sort(key=lambda c: (c[0], c[1]))
                below_candidates.sort(key=lambda c: (c[0], c[1]))

                chosen_text = ""

                if caption_direction is None:
                    # Bảng đầu tiên có caption: chọn phía gần hơn, đồng thời "khoá" hướng
                    best_dir = None
                    best_cand = None

                    if above_candidates:
                        best_dir = "above"
                        best_cand = above_candidates[0]

                    if below_candidates:
                        if best_cand is None:
                            best_dir = "below"
                            best_cand = below_candidates[0]
                        else:
                            # So sánh candidate tốt nhất 2 phía theo (priority, distance)
                            pri_a, dist_a = best_cand[0], best_cand[1]
                            pri_b, dist_b = below_candidates[0][0], below_candidates[0][1]
                            if (pri_b, dist_b) < (pri_a, dist_a):
                                best_dir = "below"
                                best_cand = below_candidates[0]

                    if best_cand is not None and best_dir is not None:
                        caption_direction = best_dir
                        chosen_text = best_cand[3].get("text", "")
                else:
                    # Các group sau dùng chung hướng đã quyết định
                    if caption_direction == "above" and above_candidates:
                        chosen_text = above_candidates[0][3].get("text", "")
                    elif caption_direction == "below" and below_candidates:
                        chosen_text = below_candidates[0][3].get("text", "")

                captions[gi] = chosen_text or ""

                if self.debug:
                    if chosen_text:
                        print(
                            f"  [caption] group {gi+1} "
                            f"(dir={caption_direction}) -> {chosen_text}"
                        )
                    else:
                        print(f"  [caption] group {gi+1} (dir={caption_direction}) -> <none>")

        return captions


    def export_to_csv(self, groups: List[List[Dict]]) -> List[str]:
        print("\nExport CSV…")
        os.makedirs(self.output_dir, exist_ok=True)
        out_files: List[str] = []

        for i, group in enumerate(groups, start=1):
            df = self.merge_table_group(group)
            pages = [int(t["page"]) for t in group]
            page_min, page_max = min(pages), max(pages)
            if page_min == page_max and len(group) == 1:
                name = f"table_{i}_page{page_min}.csv"
            else:
                name = f"table_{i}_merged_pages{page_min}-{page_max}.csv"
            path = os.path.join(self.output_dir, name)

            df.to_csv(
                path,
                index=False,
                encoding="utf-8-sig",
                na_rep="",
                lineterminator="\n",
                quoting=csv.QUOTE_MINIMAL,
            )
            print(f"  saved {path} shape={df.shape}")
            out_files.append(path)

        return out_files

    def export_to_excel(self, groups: List[List[Dict]]):
        print("\nExport Excel…")
        for i, group in enumerate(groups, start=1):
            df = self.merge_table_group(group)
            pages = [int(t["page"]) for t in group]
            page_min, page_max = min(pages), max(pages)
            if page_min == page_max and len(group) == 1:
                name = f"table_{i}_page{page_min}.xlsx"
            else:
                name = f"table_{i}_merged_pages{page_min}-{page_max}.xlsx"
            path = os.path.join(self.output_dir, name)
            df.to_excel(path, index=False, engine="openpyxl")
            print(f"  saved {path} shape={df.shape}")

    def export_to_json(self, groups: List[List[Dict]], save_files: bool = True):
        """
        Trả về list[dict] + (tuỳ chọn) ghi từng group ra file .json.
        Bổ sung trường "caption" là mô tả bảng (nếu tìm được)
        và "caption_bbox" là bounding box của caption (nếu có).
        """
        import json

        results: List[Dict[str, Any]] = []
        captions, caption_bboxes = self.detect_table_captions(groups)

        for i, group in enumerate(groups, start=1):
            df = self.merge_table_group(group)
            records = df.where(pd.notnull(df), None).to_dict(orient="records")
            pages = [int(t["page"]) for t in group]
            page_min, page_max = min(pages), max(pages)

            caption = captions[i - 1] if i - 1 < len(captions) else ""
            cap_box = caption_bboxes[i - 1] if i - 1 < len(caption_bboxes) else None

            item: Dict[str, Any] = {
                "table_id": i,
                "description": "merged" if len(group) > 1 else "single",
                "caption": caption,
                "caption_bbox": cap_box,
                "pages": {
                    "first": page_min,
                    "last": page_max,
                    "range": (
                        f"{page_min}-{page_max}"
                        if page_min != page_max
                        else f"{page_min}"
                    ),
                },
                "rows": len(df),
                "columns": len(df.columns),
                "data": records,
            }
            results.append(item)

            if save_files:
                name = (
                    f"table_{i}_merged_pages{page_min}-{page_max}.json"
                    if len(group) > 1
                    else f"table_{i}_page{page_min}.json"
                )
                path = os.path.join(self.output_dir, name)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(item, f, ensure_ascii=False, indent=2)
                print(f"  saved {path}")

        return results


# -------------------------
# Example CLI usage (optional)
# -------------------------
if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser("pdf-table-merge-textual")
    ap.add_argument("pdf", help="Path to PDF")
    ap.add_argument("--out", default="UC_table", help="Output directory")
    ap.add_argument("--min-gap-pt", type=float, default=6.0)
    ap.add_argument("--header-band", type=float, default=40.0)
    ap.add_argument("--footer-band", type=float, default=40.0)
    ap.add_argument("--ignore-pagenum-len", type=int, default=3)
    ap.add_argument("--no-debug", action="store_true", help="Silence debug prints")
    ap.add_argument("--export", choices=["csv", "excel", "json", "all"], default="csv")

    args = ap.parse_args()

    merger = PDFTableMerger(
        args.pdf,
        output_dir=args.out,
        min_gap_pt=args.min_gap_pt,
        header_band=args.header_band,
        footer_band=args.footer_band,
        ignore_pagenum_len=args.ignore_pagenum_len,
        debug=not args.no_debug,
    )

    tables = merger.detect_tables_with_positions()
    groups = merger.group_tables(tables)

    if args.export in ("csv", "all"):
        merger.export_to_csv(groups)
    if args.export in ("excel", "all"):
        merger.export_to_excel(groups)
    if args.export in ("json", "all"):
        merger.export_to_json(groups, save_files=True)
