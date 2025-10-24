#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
smart_section_cutter.py

Cắt section PDF dựa trên JSON heading {page_start, page_end, y_boundary_start, y_boundary_end, bbox, ...}
với 2 tính năng chính giúp "sát mép" và ổn định hơn:
  - Resnap (tái-bám) mép cắt theo dòng chữ thật trên trang (tránh ăn vào heading hoặc để hở quá nhiều).
  - Fallback cục bộ "cắt theo trang" ở các biên khó (trang đầu/cuối) khi toạ độ kém tin cậy.

YÊU CẦU:
    pip install pymupdf

CÁCH DÙNG (ví dụ):
    python smart_section_cutter.py \
      --pdf input.pdf \
      --json sections.json \
      --out out_dir \
      --legacy_top_origin top \
      --resnap_first --resnap_last \
      --fallback_page_edges \
      --min_gap_pt 0.5

Gợi ý:
- JSON của bạn đo y "từ mép trên trang" → dùng --legacy_top_origin top (mặc định).
- Nếu JSON đo y từ đáy trang (hệ PDF gốc) → dùng --legacy_top_origin bottom.

Tác giả: bạn và ChatGPT
"""

import argparse
import json
import math
from pathlib import Path
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF


# -------------- Utils --------------


def slugify(text: str, fallback: str = "section") -> str:
    text = (text or "").strip()
    if not text:
        return fallback
    # remove illegal filename chars, collapse spaces
    text = re.sub(r"[\\/:*?\"<>|]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return fallback
    # truncate to keep filenames reasonable
    return text[:120]


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def rect_height_ok(r: fitz.Rect, min_h: float = 0.5) -> bool:
    return (r.height) >= min_h


# -------------- Coordinate conversion --------------


def json_y_to_pymupdf_y(
    y_json: float, page_height: float, origin_mode: str = "top"
) -> float:
    """
    Convert y from JSON to PyMuPDF coordinate (origin top-left).
    - If origin_mode == "top": identity (assumes y is measured from top-down like PyMuPDF).
    - If origin_mode == "bottom": convert from bottom-up to top-down.
    """
    if origin_mode == "top":
        return y_json
    elif origin_mode == "bottom":
        return page_height - y_json
    else:
        raise ValueError(f"Unknown origin_mode: {origin_mode}")


# -------------- Text snapping helpers --------------


def first_text_y_below(
    page: fitz.Page, y_thresh: float, gap_pt: float = 1.0
) -> Optional[float]:
    """
    Trả về đỉnh (y0) của dòng chữ đầu tiên nằm dưới y_thresh + gap_pt.
    """
    rd = page.get_text("rawdict")
    cand = []
    for b in rd.get("blocks", []):
        for l in b.get("lines", []):
            x0, y0, x1, y1 = l["bbox"]
            if y1 > y_thresh + gap_pt:
                cand.append(y0)
    return min(cand) if cand else None


def last_text_y_above(
    page: fitz.Page, y_thresh: float, gap_pt: float = 1.0
) -> Optional[float]:
    """
    Trả về đáy (y1) của dòng chữ cuối cùng nằm trên y_thresh - gap_pt.
    """
    rd = page.get_text("rawdict")
    cand = []
    for b in rd.get("blocks", []):
        for l in b.get("lines", []):
            x0, y0, x1, y1 = l["bbox"]
            if y0 < y_thresh - gap_pt:
                cand.append(y1)
    return max(cand) if cand else None


def maybe_page_only_bounds(
    page: fitz.Page,
    is_start_page: bool,
    is_end_page: bool,
    y_start: float,
    y_end: float,
    top_margin_pt: float = 12.0,
) -> Tuple[float, float]:
    """
    Fallback cục bộ: nếu mép cắt quá sát viền trang (khó tin cậy), trả về biên theo trang.
    - Trang đầu: nếu y_start quá sát mép trên → lấy từ đầu trang (0).
    - Trang cuối: nếu y_end quá sát mép dưới → lấy đến cuối trang (page.height).
    """
    H = page.rect.height
    # "quá sát" = trong dải top_margin_pt tính từ mép
    if is_start_page and y_start < top_margin_pt:
        y_start = 0.0
    if is_end_page and (H - y_end) < top_margin_pt:
        y_end = H
    return y_start, y_end


# -------------- Data model --------------


@dataclass
class Section:
    level: Optional[int] = None
    numbering: Optional[str] = None
    title: Optional[str] = None
    title_raw: Optional[str] = None
    page_start: int = 1
    page_end: int = 1
    bbox: Optional[List[float]] = None
    y_boundary_start: Optional[float] = None
    y_boundary_end: Optional[float] = None
    style_features: Dict[str, Any] = field(default_factory=dict)
    section_id: Optional[str] = None

    @property
    def display_name(self) -> str:
        parts = []
        if self.numbering:
            parts.append(self.numbering)
        if self.title:
            parts.append(self.title)
        return " - ".join(parts) if parts else (self.section_id or "Section")

    def heading_font_size(self) -> Optional[float]:
        fs = self.style_features.get("font_size")
        try:
            return float(fs) if fs is not None else None
        except Exception:
            return None


# -------------- Core cutter --------------


class SectionCutter:
    def __init__(
        self,
        pdf_path: str,
        sections: List[Section],
        out_dir: str,
        origin_mode: str = "top",
        resnap_first: bool = True,
        resnap_last: bool = True,
        fallback_page_edges: bool = True,
        min_gap_pt: float = 0.5,
        pad_top_first_page: float = 0.0,
        pad_bottom_last_page: float = 0.0,
    ):
        self.pdf_path = pdf_path
        self.sections = sections
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)

        self.origin_mode = origin_mode
        self.resnap_first = resnap_first
        self.resnap_last = resnap_last
        self.fallback_page_edges = fallback_page_edges
        self.min_gap_pt = float(min_gap_pt)
        self.pad_top_first_page = float(pad_top_first_page)
        self.pad_bottom_last_page = float(pad_bottom_last_page)

        self.src_doc: fitz.Document = fitz.open(pdf_path)

    def _convert_y(self, page: fitz.Page, y_json: float) -> float:
        return json_y_to_pymupdf_y(y_json, page.rect.height, self.origin_mode)

    def _effective_font_eps(self, s: Section) -> Tuple[float, float]:
        fs = s.heading_font_size()
        if fs is None:
            return (0.0, 0.0)
        # EPS động nhẹ theo cỡ font để tránh đè chữ khi resnap
        return (0.15 * fs, 0.15 * fs)  # (top_eps, bottom_eps)

    def cut_all(self) -> None:
        for idx, s in enumerate(self.sections):
            try:
                self._cut_one(
                    idx,
                    s,
                    self.sections[idx + 1] if idx + 1 < len(self.sections) else None,
                )
            except Exception as e:
                print(f"[WARN] Bỏ qua section #{idx+1} ({s.display_name}): {e}")

    def _cut_one(self, idx: int, s: Section, next_s: Optional[Section]) -> None:
        p0 = s.page_start
        p1 = s.page_end
        if p0 < 1 or p1 < 1 or p0 > p1 or p1 > len(self.src_doc):
            raise ValueError(
                f"Trang không hợp lệ: {p0}..{p1} (pdf có {len(self.src_doc)} trang)"
            )

        page_start = self.src_doc[p0 - 1]
        page_end = self.src_doc[p1 - 1]

        # --- lấy y_start / y_end từ JSON (theo từng trang đầu/cuối tương ứng)
        if s.y_boundary_start is None:
            raise ValueError("Thiếu y_boundary_start trong JSON")
        y_start = self._convert_y(page_start, float(s.y_boundary_start))

        if s.y_boundary_end is None:
            # nếu thiếu, mặc định đến cuối trang cuối
            y_end = page_end.rect.height
        else:
            y_end = self._convert_y(page_end, float(s.y_boundary_end))

        # --- EPS động theo font size heading
        eps_top, eps_bottom = self._effective_font_eps(s)

        # --- resnap mép trên ở trang đầu
        if self.resnap_first:
            y1 = first_text_y_below(
                page_start, y_start, gap_pt=max(0.5, self.min_gap_pt)
            )
            if y1 is not None:
                y_start = max(y_start, y1 + self.pad_top_first_page)

        # --- nếu next section bắt đầu cùng trang với trang cuối → chặn chồng lấn
        if (
            next_s
            and next_s.page_start == s.page_end
            and next_s.y_boundary_start is not None
        ):
            next_y = self._convert_y(page_end, float(next_s.y_boundary_start))
            # đảm bảo có khoảng cách nhỏ để không ăn vào heading kế
            y_end = min(y_end, next_y - max(0.5, self.min_gap_pt))

        # --- resnap mép dưới ở trang cuối
        if self.resnap_last:
            y2 = last_text_y_above(page_end, y_end, gap_pt=max(0.5, self.min_gap_pt))
            if y2 is not None:
                y_end = min(y_end, y2 - self.pad_bottom_last_page)

        # --- Fallback cục bộ theo mép trang (trang đầu / trang cuối)
        if self.fallback_page_edges:
            y_start, _ = maybe_page_only_bounds(
                page_start, True, False, y_start, y_end, top_margin_pt=12.0
            )
            _, y_end = maybe_page_only_bounds(
                page_end, False, True, y_start, y_end, top_margin_pt=12.0
            )

        # --- cắt
        out_pdf = fitz.open()
        for pn in range(p0, p1 + 1):
            spage = self.src_doc[pn - 1]
            rect = spage.rect
            clip = fitz.Rect(rect.x0, rect.y0, rect.x1, rect.y1)  # full width
            if pn == p0 == p1:
                # section nằm gọn trong một trang
                clip.y0 = clamp(y_start, 0.0, rect.height)
                clip.y1 = clamp(y_end, 0.0, rect.height)
            elif pn == p0:
                clip.y0 = clamp(y_start, 0.0, rect.height)
            elif pn == p1:
                clip.y1 = clamp(y_end, 0.0, rect.height)
            # giữa thì để full page

            # tránh clip ngược
            if clip.y1 - clip.y0 < 0.5:
                continue

            # tạo trang đích có đúng kích thước phần cắt
            target = fitz.Rect(0, 0, clip.width, clip.height)
            npage = out_pdf.new_page(width=target.width, height=target.height)
            npage.show_pdf_page(target, self.src_doc, pn - 1, clip=clip)

        # --- xuất file
        if len(out_pdf) == 0:
            print(f"[INFO] Không có nội dung để cắt cho: {s.display_name}")
            return

        base = f"{idx+1:03d}-{slugify(s.display_name)}"
        out_path = self.out_dir / f"{base}.pdf"
        out_pdf.save(out_path)
        out_pdf.close()
        print(f"[OK] {s.display_name}  →  {out_path.name}")

    def close(self):
        if self.src_doc:
            self.src_doc.close()


# -------------- Load JSON --------------


def load_sections(json_path: str) -> List[Section]:
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict) and "sections" in data:
        items = data["sections"]
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("File JSON phải là list các section hoặc có key 'sections'")

    sections: List[Section] = []
    for it in items:
        sections.append(
            Section(
                level=it.get("level"),
                numbering=it.get("numbering"),
                title=it.get("title"),
                title_raw=it.get("title_raw"),
                page_start=int(it.get("page_start")),
                page_end=int(it.get("page_end")),
                bbox=it.get("bbox"),
                y_boundary_start=it.get("y_boundary_start"),
                y_boundary_end=it.get("y_boundary_end"),
                style_features=it.get("style_features", {}) or {},
                section_id=it.get("section_id"),
            )
        )
    return sections


# -------------- CLI --------------


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Cắt section PDF thông minh (resnap + page-edge fallback) từ JSON heading."
    )
    p.add_argument("--pdf", required=True, help="Đường dẫn PDF đầu vào")
    p.add_argument("--json", required=True, help="Đường dẫn JSON sections")
    p.add_argument("--out", required=True, help="Thư mục xuất PDF đã cắt")

    p.add_argument(
        "--legacy_top_origin",
        choices=["top", "bottom"],
        default="top",
        help="JSON y đo từ 'top' (mặc định) hay 'bottom' của trang",
    )

    p.add_argument(
        "--resnap_first", action="store_true", help="Resnap mép trên (trang đầu)"
    )
    p.add_argument(
        "--resnap_last", action="store_true", help="Resnap mép dưới (trang cuối)"
    )
    p.add_argument(
        "--fallback_page_edges",
        action="store_true",
        help="Bật fallback cục bộ theo mép trang cho trang đầu/cuối",
    )

    p.add_argument(
        "--min_gap_pt",
        type=float,
        default=0.5,
        help="Khoảng cách an toàn tối thiểu (pt) để tránh chồng lấn với heading kế",
    )
    p.add_argument(
        "--pad_top_first_page",
        type=float,
        default=0.0,
        help="Đệm thêm (pt) ở mép trên sau khi resnap",
    )
    p.add_argument(
        "--pad_bottom_last_page",
        type=float,
        default=0.0,
        help="Đệm thêm (pt) ở mép dưới sau khi resnap",
    )

    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    sections = load_sections(args.json)

    cutter = SectionCutter(
        pdf_path=args.pdf,
        sections=sections,
        out_dir=args.out,
        origin_mode=args.legacy_top_origin,
        resnap_first=bool(args.resnap_first),
        resnap_last=bool(args.resnap_last),
        fallback_page_edges=bool(args.fallback_page_edges),
        min_gap_pt=float(args.min_gap_pt),
        pad_top_first_page=float(args.pad_top_first_page),
        pad_bottom_last_page=float(args.pad_bottom_last_page),
    )

    try:
        cutter.cut_all()
    finally:
        cutter.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
