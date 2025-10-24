# select_usecase_heading_from_heading_json.py
# Usage:
#   python select_usecase_heading_from_heading_json.py --input in.json --output out.json
import json, re, unicodedata, argparse

POS_CORE = {
    "use case",
    "usecase",
    "ca su dung",
    "truong hop su dung",
    "trường hợp sử dụng",
    "các ca sử dụng",
    "cac ca su dung",
}
POS_TEXT = {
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
NEG_DIAGRAM = {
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


def strip_diacritics(s: str) -> str:
    import unicodedata

    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFC", s)


def norm(s: str) -> str:
    import re

    if s is None:
        return ""
    s = strip_diacritics(s)
    s = s.replace("đ", "d").replace("Đ", "D")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


POS_CORE_N = {norm(x) for x in POS_CORE}
POS_TEXT_N = {norm(x) for x in POS_TEXT}
NEG_DIAGRAM_N = {norm(x) for x in NEG_DIAGRAM}


def base_title(text: str) -> str:
    import re

    return re.split(r"\s*[:——-]\s*", text or "", maxsplit=1)[0].strip().rstrip(" .:")


def remove_numbering_prefix(text: str) -> str:
    import re

    return re.sub(r"^\s*\d+(?:\.\d+){0,6}\.?\s*", "", text or "")


def classify_uc_label(text: str) -> str:
    t = norm(remove_numbering_prefix(base_title(text or "")))
    has_core = any(k in t for k in POS_CORE_N)
    has_text = any(k in t for k in POS_TEXT_N)
    has_diagram = any(k in t for k in NEG_DIAGRAM_N)
    if has_diagram:
        return "uc_diagram"
    if has_core and has_text:
        return "uc_text"
    if has_core:
        return "uc_generic"
    return "none"


def pick_usecase_heading(items):
    def sort_key(h):
        level = h.get("level", 99)
        page = h.get("page_start", 10**9)
        y0 = h.get("y_boundary_start", 10**9)
        return (
            level if isinstance(level, int) else 99,
            page if isinstance(page, (int, float)) else 10**9,
            y0 if isinstance(y0, (int, float)) else 10**9,
        )

    ann = []
    for h in items:
        text = h.get("title_raw") or h.get("title") or ""
        ann.append((classify_uc_label(text), h))
    uc_text = [h for lbl, h in ann if lbl == "uc_text"]
    uc_generic = [h for lbl, h in ann if lbl == "uc_generic"]
    uc_text.sort(key=sort_key)
    uc_generic.sort(key=sort_key)
    if uc_text:
        return uc_text[0]
    if uc_generic:
        return uc_generic[0]
    return sorted(items, key=sort_key)[0] if items else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--input", required=True, help="Path to heading JSON (list of headings)"
    )
    ap.add_argument(
        "--output",
        required=True,
        help="Path to write selected heading JSON (list with 1 object)",
    )
    args = ap.parse_args()
    with open(args.input, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("headings"), list):
        items = data["headings"]
    else:
        items = []
    selected = pick_usecase_heading(items)
    out_obj = [selected] if selected else []
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(out_obj, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
