"""
UseCaseHeadingSelector
----------------------

Chuyển đổi từ script CLI gốc (select_usecase_heading_from_heading_json.py)
thành class có thể import, đồng thời giữ CLI tương thích.

Tính năng:
- select_from_list(items: list[dict]) -> dict | None
- select_from_file(path: str) -> dict | None
- save_selected(input_path: str, output_path: str) -> None (giữ hành vi CLI cũ: ghi [selected] vào file)

Ví dụ dùng trong code (list[dict] đã có sẵn, không cần file JSON):

    from usecase_heading_selector import UseCaseHeadingSelector

    selector = UseCaseHeadingSelector()
    items = [
        {"level": 2, "title_raw": "3.4.Đặc tả các usecase:", "page_start": 27},
        {"level": 1, "title_raw": "Chương 1. Giới thiệu", "page_start": 1},
    ]
    selected = selector.select_from_list(items)
    print(selected)

Chạy CLI (tương thích file gốc):

    python usecase_heading_selector.py --input in.json --output out.json

"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional


class UseCaseHeadingSelector:
    """Chọn heading Use Case (bản text, không phải diagram) từ danh sách headings.

    Logic phân loại giữ nguyên từ bản script gốc:
      - POS_CORE: các cụm cho thấy đây là Use Case / ca sử dụng
      - POS_TEXT: các cụm cho thấy đây là phần mô tả/đặc tả (text), không phải diagram
      - NEG_DIAGRAM: các cụm thể hiện diagram/UML cần loại

    Thứ tự ưu tiên:
      1) uc_text (vừa có core vừa có text, không có diagram)
      2) uc_generic (chỉ có core, không text, không diagram)
      3) fallback: heading đầu theo sort(level, page_start, y_boundary_start)
    """

    # --- Từ điển tín hiệu (có thể mở rộng qua constructor) ---
    DEFAULT_POS_CORE = {
        "Đặc tả"
        "Đặc tả"
        "CA SỬ DỤNG",
        "ca sửdụng",
        "ca sử dụng",
        "các ca sử dụng",
        "use case",
        "usecase",
        "ca su dung",
        "truong hop su dung",
        "trường hợp sử dụng",
        "cac ca su dung",
    }
    DEFAULT_POS_TEXT = {
        "Đặc tả"
        "chính",
        "dac ta",
        "đặc tả",
        "mo ta",
        "mô tả",
        "chi tiet",
        "chi tiết",
        "overview",
        "tong quan",
        "tổng quan",
        "specification",
        "description",
        
    }
    DEFAULT_NEG_DIAGRAM = {
        "giới thiệu"
        "Phụ lục A: Thuật ngữ",
        "Phụ lục A: Thuật",
        "LỜI CAM ĐOAN",
        "phụ lục",
        "thuật ngữ",
        "cam đoan",
        "Phân tích", 
        "bieu do",
        "biểu đồ",
        "so do",
        "sơ đồ",
        "diagram",
        "uml",
        "use case diagram",
        "use-case diagram",
        "biểu đồ use case",
        "bieu do use case",
    }

    def __init__(
        self,
        pos_core: Optional[Iterable[str]] = None,
        pos_text: Optional[Iterable[str]] = None,
        neg_diagram: Optional[Iterable[str]] = None,
    ) -> None:
        # Cho phép tuỳ biến từ khoá, mặc định dùng bộ đã định nghĩa
        self.POS_CORE = (
            set(pos_core) if pos_core is not None else set(self.DEFAULT_POS_CORE)
        )
        self.POS_TEXT = (
            set(pos_text) if pos_text is not None else set(self.DEFAULT_POS_TEXT)
        )
        self.NEG_DIAGRAM = (
            set(neg_diagram)
            if neg_diagram is not None
            else set(self.DEFAULT_NEG_DIAGRAM)
        )

        # Tiền xử lý chuẩn hoá
        self.POS_CORE_N = {self._norm(x) for x in self.POS_CORE}
        self.POS_TEXT_N = {self._norm(x) for x in self.POS_TEXT}
        self.NEG_DIAGRAM_N = {self._norm(x) for x in self.NEG_DIAGRAM}

    # ----------------------- Utilities -----------------------
    @staticmethod
    def _strip_diacritics(s: str) -> str:
        s = unicodedata.normalize("NFD", s)
        s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
        return unicodedata.normalize("NFC", s)

    @classmethod
    def _norm(cls, s: Optional[str]) -> str:
        if s is None:
            return ""
        s = cls._strip_diacritics(s)
        s = s.replace("đ", "d").replace("Đ", "D")
        s = re.sub(r"\s+", " ", s).strip().lower()
        return s

    @staticmethod
    def _base_title(text: Optional[str]) -> str:
        # Cắt bỏ phần sau dấu ": — -" nếu có, chỉ giữ phần tiêu đề chính
        return (
            re.split(r"\s*[:——-]\s*", text or "", maxsplit=1)[0].strip().rstrip(" .:")
        )

    @staticmethod
    def _remove_numbering_prefix(text: Optional[str]) -> str:
        # Bỏ tiền tố đánh số kiểu "3.4." hoặc "3.4.1 " ở đầu
        return re.sub(r"^\s*\d+(?:\.\d+){0,6}\.?\s*", "", text or "")

    # -------------------- Phân loại heading --------------------
    def _classify_uc_label(self, text: Optional[str]) -> str:
        # Dùng full title (chỉ bỏ numbering) để không mất phần sau ":" khi kiểm tra.
        # VD: "CHƯƠNG III: CA SỬ DỤNG" cần giữ "CA SỬ DỤNG" để match POS_CORE.
        t = self._norm(self._remove_numbering_prefix(text or ""))
        has_core = any(k in t for k in self.POS_CORE_N)
        has_text = any(k in t for k in self.POS_TEXT_N)
        has_diagram = any(k in t for k in self.NEG_DIAGRAM_N)
        if has_diagram:
            return "uc_diagram"
        if has_core and has_text:
            return "uc_text"
        if has_core:
            return "uc_generic"
        return "none"

    # ---------------------- Chọn heading ----------------------
    @staticmethod
    def _sort_key(h: Dict[str, Any]):
        level = h.get("level", 99)
        page = h.get("page_start", 10**9)
        y0 = h.get("y_boundary_start", 10**9)
        return (
            level if isinstance(level, int) else 99,
            page if isinstance(page, (int, float)) else 10**9,
            y0 if isinstance(y0, (int, float)) else 10**9,
        )

    def pick_usecase_heading(
        self, items: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """Trả về 1 heading phù hợp nhất theo luật ở phần mô tả class."""
        ann = []
        for h in items or []:
            text = h.get("title_raw") or h.get("title") or ""
            ann.append((self._classify_uc_label(text), h))

        uc_text = [h for lbl, h in ann if lbl == "uc_text"]
        uc_generic = [h for lbl, h in ann if lbl == "uc_generic"]
        uc_text.sort(key=self._sort_key)
        uc_generic.sort(key=self._sort_key)

        if uc_text:
            return uc_text[0]
        if uc_generic:
            return uc_generic[0]
        # Fallback: chỉ chọn trong "none", loại trừ uc_diagram (phụ lục, thuật ngữ...)
        none_items = [h for lbl, h in ann if lbl == "none"]
        if none_items:
            none_items.sort(key=self._sort_key)
            return none_items[0]
        return None

    # ----------------------- Public APIs -----------------------
    def select_from_list(self, items: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Chọn heading trực tiếp từ list[dict] (JSON đã load sẵn).

        Parameters
        ----------
        items: list[dict]
            Danh sách headings. Mỗi phần tử là dict như: {
                "level": int,
                "title_raw"|"title": str,
                "page_start": int,
                "y_boundary_start": float,
                ...
            }
        Returns
        -------
        dict | None: heading đã chọn hoặc None nếu rỗng.
        """
        return self.pick_usecase_heading(items or [])

    def select_from_file(self, path: str) -> Optional[Dict[str, Any]]:
        """Đọc file JSON và chọn heading.

        Hỗ trợ 2 format:
        - [ {...}, {...} ]
        - { "headings": [ {...}, {...} ] }
        """
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict) and isinstance(data.get("headings"), list):
            items = data["headings"]
        else:
            items = []
        return self.pick_usecase_heading(items)

    def save_selected(self, input_path: str, output_path: str) -> None:
        """Giữ hành vi CLI cũ: ghi kết quả theo dạng [selected] vào output JSON."""
        selected = self.select_from_file(input_path)
        out_obj = [selected] if selected else []
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(out_obj, f, ensure_ascii=False, indent=2)


# ---------------------------- CLI ----------------------------


def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Select one Use Case heading from a heading JSON file",
    )
    ap.add_argument(
        "--input",
        required=True,
        help="Path to heading JSON (list or {headings: [...]})",
    )
    ap.add_argument(
        "--output",
        required=True,
        help="Path to write selected heading JSON (list with 1 object)",
    )
    return ap


def main():
    ap = _build_arg_parser()
    args = ap.parse_args()

    selector = UseCaseHeadingSelector()
    selector.save_selected(args.input, args.output)


if __name__ == "__main__":
    main()
