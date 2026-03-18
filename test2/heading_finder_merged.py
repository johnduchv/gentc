#!/usr/bin/env python3
"""
HeadingSectionFinder (class-based) với logic matching nâng cao:

- API tương thích với bản class cũ (4693ffcb-476d-4686-a6e0-76d8d8747fe0.py):
    finder = HeadingSectionFinder(debug=False)
    headings = finder.extract_from_path(pdf_path, toc_items)

- Bên trong dùng thuật toán đã được fix + nâng cấp từ
  ee3c2406-b0ec-4190-bed0-8f80f39dfd17.py:
    * join 2–3 dòng heading (vertical & horizontal),
    * bỏ các dòng mang tính TOC,
    * scoring tolerant (strip "Chương/Mục 1.2"),
    * search ±n trang quanh page_hint, ...

- Hỗ trợ TOC:
    * list[str] (mỗi string 1 dòng "1. Giới thiệu ... 3"),
    * list[dict] (title_core/title, numbering, page_hint/page, raw, ...),
    * hoặc path tới file .txt / .json.

Kết quả: list[dict] với các field:
    level, numbering, title, title_raw,
    page_start, page_end (1-based),
    bbox, y_boundary_start, y_boundary_end,
    toc_ref, match_score, match_method,
    style_features, section_id
"""

from __future__ import annotations

import json
import re
import unicodedata as ud
import statistics as stats
from dataclasses import dataclass, asdict
from typing import List, Optional, Dict, Any, Tuple, Iterable, Union

try:
    from rapidfuzz import fuzz

    def fuzzy_ratio(a: str, b: str) -> float:
        return fuzz.token_set_ratio(a, b) / 100.0

    def fuzzy_ratio_raw(a: str, b: str) -> float:
        return fuzz.QRatio(a, b) / 100.0

except Exception:  # fallback nếu không có rapidfuzz
    import difflib

    def fuzzy_ratio(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio()

    fuzzy_ratio_raw = fuzzy_ratio

import fitz  # PyMuPDF


# ===================== CONSTANTS & NORMALIZATION =====================

NBSP = "\u00a0"
INVISIBLES = ["\u200b", "\u200c", "\u200d", "\ufeff"]
DOTLIKE = r"[\.·•∙‧・⸱·]"

_ws_re = re.compile(r"\s+")
_hyphen_linebreak_re = re.compile(r"-\s*\n")
_num_sep_re = re.compile(r"\s*(?:" + DOTLIKE + r"|\-|\s)\s*")

# Numbering patterns (robust)
_num_prefix_re = re.compile(
    r"^\s*(?:ch[uư]ơng|m[uư]c|section|§)?\s*(\d+(?:\s*(?:"
    + DOTLIKE
    + r"|\-|\s)\s*\d+)*)\s*\.?\s*",
    re.IGNORECASE,
)

_chapter_only_re = re.compile(
    r"^\s*(ch[uư]ơng|chapter)\s+(\d+)\s*\.?\s*",
    re.IGNORECASE,
)

# Sử dụng cho strip structural
_chuong_re = re.compile(
    r"^(?:chương|chuong|chapter)\s*\d+\s*[:.\-–—/]?\s*",
    re.IGNORECASE,
)
_muc_re = re.compile(
    r"^(?:mục|muc|section)\s*\d+(?:\.\d+)*\s*[:.\-–—/]?\s*",
    re.IGNORECASE,
)

# Numbering-tolerance helpers
_re_chapter_words = re.compile(
    r"^(?:ch(?:ư|u)ơng|chuong|chapter|ph(?:ầ|a)n|phan|part)\s*(?:\d+|[MDCLXVI]+)\s*[:.\-–—/]*\s*",
    re.IGNORECASE,
)
_re_section_words = re.compile(
    r"^(?:m(?:ụ|u)c|muc|section)\s*\d+(?:\.\d+)*\s*[:.\-–—/]*\s*",
    re.IGNORECASE,
)
_re_leading_digits = re.compile(r"^\d+(?:\.\d+)*\s*[:.\-–—/]*\s*")

_def_dot_sub_re = re.compile(DOTLIKE)


def normalize_unicode(s: str) -> str:
    if not s:
        return s
    s = s.replace(NBSP, " ")
    for ch in INVISIBLES:
        s = s.replace(ch, "")
    s = ud.normalize("NFKC", s)
    return s


def normalize_dots(s: str) -> str:
    return _def_dot_sub_re.sub(".", s)


def normalize_whitespace_keep_one(s: str) -> str:
    s = _hyphen_linebreak_re.sub("", s)
    s = s.replace("\n", " ")
    s = _ws_re.sub(" ", s).strip()
    return s


def strip_diacritics(s: str) -> str:
    nfkd = ud.normalize("NFKD", s)
    return "".join(c for c in nfkd if not ud.combining(c))


def squash_spaces(s: str) -> str:
    return s.replace(" ", "")


def canonical_numbering_from_text(s: str) -> Tuple[Optional[str], str]:
    """
    Tách số chương/mục và title core từ text, xử lý trường hợp:
      "Chương 5.Xây dựng AI" (dính dấu chấm).
    Trả về: (numbering, title_core)
    """
    s0 = normalize_unicode(s)
    s1 = normalize_dots(s0)
    s1 = normalize_whitespace_keep_one(s1)

    # case "Chương 5 ..."
    chapter_match = _chapter_only_re.search(s1)
    if chapter_match:
        num = chapter_match.group(2)
        title_core = s1[chapter_match.end() :].strip()
        if title_core.startswith("."):
            title_core = title_core[1:].strip()
        return num, title_core

    # standard: "5.1", "5.1.1"
    m = _num_prefix_re.search(s1)
    if m:
        raw_num = m.group(1)
        parts = [p for p in _num_sep_re.split(raw_num) if p]
        if parts:
            num = ".".join(parts)
            if num.endswith("."):
                num = num[:-1]
            title_core = s1[m.end() :].strip()
            if title_core.startswith("."):
                title_core = title_core[1:].strip()
            return num, title_core

    return None, s1


def to_token_and_variants(s: str) -> Tuple[str, str, str]:
    s = normalize_unicode(s)
    s = normalize_dots(s)
    token = normalize_whitespace_keep_one(s).lower()
    squash = squash_spaces(token)
    nodiac_squash = squash_spaces(strip_diacritics(token))
    return token, squash, nodiac_squash


def _strip_structural_prefix(s: str) -> str:
    """Bỏ tiền tố 'Chương 1', 'Mục 2.3', ... (dạng strong)."""
    if not s:
        return s
    ss = normalize_unicode(s or "")
    ss = normalize_dots(ss)
    ss = _chuong_re.sub("", ss)
    ss = _muc_re.sub("", ss)
    return ss.strip()


def _strip_structural_prefix_soft(s: str) -> str:
    """Bỏ phần số ở đầu, tolerant hơn."""
    if not s:
        return s
    t = normalize_unicode(s or "")
    t = normalize_dots(t)
    return _re_leading_digits.sub("", t).strip()


def _strip_structural_prefix_hard(s: str) -> str:
    """Bỏ luôn cả từ 'Chương/Mục/Section' + số ở đầu."""
    if not s:
        return s
    t = normalize_unicode(s or "")
    t = normalize_dots(t)
    t2 = _re_chapter_words.sub("", t)
    t2 = _re_section_words.sub("", t2)
    if t2 != t:
        return t2.strip()
    return _re_leading_digits.sub("", t).strip()


# ===================== DATA MODELS =====================

@dataclass
class Anchor:
    numbering: Optional[str]
    title_core: str
    page_hint: int  # 0-based
    level: Optional[int]
    raw: str  # original TOC line


@dataclass
class Candidate:
    page: int  # 0-based
    text_raw: str
    text_token: str
    text_squash: str
    text_nodiac_squash: str
    numbering: Optional[str]
    title_core: str
    bbox: Tuple[float, float, float, float]
    y_top: float
    y_bottom: float
    font_size: float
    is_bold: bool
    # extra flags/layout features
    is_on_toc_page: bool = False
    is_toc_like_line: bool = False
    has_body_after: bool = False
    is_indented: bool = False
    body_likelihood: float = 0.0


@dataclass
class MatchResult:
    level: int
    numbering: Optional[str]
    title: str
    title_raw: str
    page_start: int  # 0-based
    bbox: Tuple[float, float, float, float]
    y_boundary_start: float
    page_end: Optional[int]  # 0-based
    y_boundary_end: Optional[float]
    toc_ref: Dict[str, Any]
    match_score: float
    match_method: str
    style_features: Dict[str, Any]
    section_id: str


# ===================== TOC DETECTION (PAGE/TEXT) =====================

_page_at_end_re = re.compile(r"^(.*?)(\.{2,}|\s+)?(\d+)\s*$")
_toc_tail_num = re.compile(r"\d+\s*$")
_toc_spaced_dots = re.compile(r"(?:\s?\.\s?){3,}\s*\d+$")
_bold_name_re = re.compile(r"bold", re.IGNORECASE)


def _is_toc_like_text(s: str) -> bool:
    if not s:
        return False
    t = normalize_dots(s)
    tail = t.strip()[-160:]
    if not _toc_tail_num.search(tail):
        return False
    dot_count = tail.count(".")
    if dot_count >= 3:
        return True
    if _toc_spaced_dots.search(tail):
        return True
    if any(ch in tail for ch in ("·", "•", "–", "—")) and dot_count >= 1:
        return True
    return False


def _is_toc_page(page: fitz.Page) -> bool:
    txt = (page.get_text("text") or "").lower()
    if "mục lục" in txt or "table of contents" in txt:
        return True
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    cnt = 0
    for ln in lines:
        t = normalize_dots(ln)
        tail = t[-120:]
        if _toc_tail_num.search(tail) and (
            tail.count(".") >= 3 or _toc_spaced_dots.search(tail)
        ):
            cnt += 1
            if cnt >= 6:
                return True
    return False


# ===================== BODY-EVIDENCE & LAYOUT HELPERS =====================

@dataclass
class _LineRec:
    text: str
    bbox: Tuple[float, float, float, float]
    y_top: float
    y_bottom: float
    font_size: float
    is_bold: bool


def _page_lines(page: fitz.Page):
    """Trích tất cả line text (dùng cho join + analysis)."""
    d = page.get_text("dict")
    spans_all = []
    lines: List[_LineRec] = []

    for b in d.get("blocks", []):
        for l in b.get("lines", []):
            spans = l.get("spans", [])
            if not spans:
                continue
            raw = "".join(s.get("text", "") for s in spans).strip()
            if not raw:
                continue
            xs: List[float] = []
            ys: List[float] = []
            any_bold = False
            max_size = 0.0
            for s in spans:
                max_size = max(max_size, s.get("size", 0.0))
                any_bold = any_bold or bool(_bold_name_re.search(s.get("font", "")))
                bb = s.get("bbox")
                if bb:
                    l_, t_, r_, b_ = bb
                    xs += [l_, r_]
                    ys += [t_, b_]
                spans_all.append(s)
            if not xs or not ys:
                continue
            lft, top, rgt, btm = min(xs), min(ys), max(xs), max(ys)
            lines.append(
                _LineRec(
                    text=raw,
                    bbox=(lft, top, rgt, btm),
                    y_top=top,
                    y_bottom=btm,
                    font_size=max_size,
                    is_bold=any_bold,
                )
            )

    if spans_all:
        sizes = [s.get("size", 0.0) for s in spans_all]
        med = stats.median(sizes)
        p80 = stats.quantiles(sizes, n=5)[-1] if len(sizes) >= 5 else med
    else:
        med, p80 = 10.0, 12.0

    return lines, med, p80


def _paragraph_after(lines: List[_LineRec], idx: int, med_font: float) -> bool:
    """Kiểm tra xem sau dòng idx có đoạn body text hay không."""
    total_chars = 0
    valid_lines = 0
    for j in range(idx + 1, min(idx + 7, len(lines))):
        ln = lines[j]
        t = (ln.text or "").strip()
        if not t:
            continue
        if _is_toc_like_text(t):
            return False
        if ln.font_size <= med_font + 0.8:
            total_chars += len(t)
            valid_lines += 1
    return valid_lines >= 1 and total_chars >= 60


def _indent_ref(lines: List[_LineRec]) -> float:
    xs = sorted(ln.bbox[0] for ln in lines if isinstance(ln.bbox[0], (int, float)))
    if not xs:
        return 0.0
    k = max(0, int(0.1 * len(xs)) - 1)
    return xs[k]


def _looks_headingish(txt: str) -> bool:
    low = txt.lower()
    if re.match(r"^ch[uư]ơng\s+\w+", low):
        return True
    if re.match(r"^\d+(\.\d+)*\s", low):
        return True
    if re.match(r"^[ivxlcdm]+\s", low):
        return True
    return False


# ===================== JOIN CONFIG =====================

class _JOIN_CONF:
    MAX_GAP_PT: float = 48.0
    GAP_K_BY_SIZE: float = 0.40
    X_TOL_PT: float = 12.0
    SIZE_DELTA_PT: float = 1.0
    MAX_MERGED_LEN: int = 140
    OVERLAP_X_RATIO: float = 0.60
    TRY_THREE_LINES: bool = True
    PENALTY: float = 0.005  # penalty cho candidate join 2–3 dòng


def _h_overlap_ratio(a: Tuple[float, float, float, float],
                     b: Tuple[float, float, float, float]) -> float:
    l1, _, r1, _ = a
    l2, _, r2, _ = b
    inter = max(0.0, min(r1, r2) - max(l1, l2))
    span = max((r1 - l1), (r2 - l2), 1e-6)
    return inter / span


def _can_join_pair(a: _LineRec, b: _LineRec, med: float, p80: float,
                   conf: _JOIN_CONF) -> bool:
    max_font = max(a.font_size, b.font_size)
    max_gap = max(conf.MAX_GAP_PT, conf.GAP_K_BY_SIZE * max_font + 1.5)
    gap = b.y_top - a.y_bottom
    if gap < -1 or gap > max_gap:
        return False

    ax, bx = a.bbox[0], b.bbox[0]
    ac = (a.bbox[0] + a.bbox[2]) / 2.0
    bc = (b.bbox[0] + b.bbox[2]) / 2.0
    same_left = abs(ax - bx) <= conf.X_TOL_PT
    same_center = abs(ac - bc) <= conf.X_TOL_PT
    overlap_ok = _h_overlap_ratio(a.bbox, b.bbox) >= conf.OVERLAP_X_RATIO
    if not (same_left or same_center or overlap_ok):
        return False

    if abs(a.font_size - b.font_size) > conf.SIZE_DELTA_PT:
        return False

    prominent_a = (a.font_size >= p80) or (a.font_size >= med + 1.0) or a.is_bold
    prominent_b = (b.font_size >= p80) or (b.font_size >= med + 1.0) or b.is_bold
    if not (prominent_a or prominent_b):
        return False

    merged_len = len(
        normalize_whitespace_keep_one(a.text)
        + " "
        + normalize_whitespace_keep_one(b.text)
    )
    if merged_len > conf.MAX_MERGED_LEN:
        return False

    return True


def _merge_text(*txts: str) -> str:
    return normalize_whitespace_keep_one(
        " ".join(t.strip() for t in txts if t and t.strip())
    )


def _mk_cand_from_lines(page: fitz.Page, lines: List[_LineRec]) -> Optional[Candidate]:
    if not lines:
        return None
    merged_text = _merge_text(*[ln.text for ln in lines])
    if not merged_text:
        return None

    token, squash, nodiac_squash = to_token_and_variants(merged_text)
    num, title_core = canonical_numbering_from_text(merged_text)
    has_numbering = num is not None
    style_prominent = any(ln.is_bold for ln in lines) or max(
        ln.font_size for ln in lines
    ) >= 12.0

    if not (has_numbering or _looks_headingish(merged_text) or style_prominent):
        return None

    lft = min(ln.bbox[0] for ln in lines)
    top = min(ln.bbox[1] for ln in lines)
    rgt = max(ln.bbox[2] for ln in lines)
    btm = max(ln.bbox[3] for ln in lines)

    # thêm body likelihood / indent tương tự page_candidates
    is_toc_pg = _is_toc_page(page)
    is_toc_like = _is_toc_like_text(merged_text)
    all_lines, med_font, _p80 = _page_lines(page)
    indent_ref = _indent_ref(all_lines)
    yb = max(ln.bbox[3] for ln in lines)
    idx = 0
    for i, L in enumerate(all_lines):
        if abs(L.y_bottom - yb) <= 1.5:
            idx = i
            break
    has_para = _paragraph_after(all_lines, idx, med_font)
    is_ind = (lft - (indent_ref or 0.0)) >= 24.0
    near_top = min(ln.y_top for ln in lines) <= 200.0
    style_prominent2 = any(ln.is_bold for ln in lines) or (
        max(ln.font_size for ln in lines) >= med_font + 1.0
    )
    body_lik = 0.0
    if has_para:
        body_lik += 0.5
    if style_prominent2:
        body_lik += 0.3
    if near_top:
        body_lik += 0.1
    if is_ind:
        body_lik -= 0.25
    body_lik = max(0.0, min(1.0, body_lik))

    return Candidate(
        page=page.number,
        text_raw=merged_text,
        text_token=token,
        text_squash=squash,
        text_nodiac_squash=nodiac_squash,
        numbering=num,
        title_core=title_core,
        bbox=(lft, top, rgt, btm),
        y_top=top,
        y_bottom=btm,
        font_size=max(ln.font_size for ln in lines),
        is_bold=any(ln.is_bold for ln in lines),
        is_on_toc_page=is_toc_pg,
        is_toc_like_line=is_toc_like,
        has_body_after=has_para,
        is_indented=is_ind,
        body_likelihood=body_lik,
    )


def page_joined_candidates(page: fitz.Page, conf: _JOIN_CONF) -> List[Candidate]:
    """Tạo ứng viên ghép 2–3 dòng (vertical) + horizontal (number + title cùng baseline)."""
    lines, med, p80 = _page_lines(page)
    out: List[Candidate] = []

    # pair vertical
    for i in range(len(lines) - 1):
        a, b = lines[i], lines[i + 1]
        if _can_join_pair(a, b, med, p80, conf):
            c = _mk_cand_from_lines(page, [a, b])
            if c:
                out.append(c)

    # triplet vertical
    if conf.TRY_THREE_LINES and len(lines) >= 3:
        for i in range(len(lines) - 2):
            a, b, c = lines[i], lines[i + 1], lines[i + 2]
            if _can_join_pair(a, b, med, p80, conf) and _can_join_pair(
                b, c, med, p80, conf
            ):
                cd = _mk_cand_from_lines(page, [a, b, c])
                if cd:
                    out.append(cd)

    # horizontal join: numbering + title trên cùng baseline
    def _looks_number_only(t: str) -> bool:
        low = t.strip().lower()
        if re.fullmatch(r"\d+(\.\d+){0,3}", low):
            return True
        if re.fullmatch(r"ch[uư]ơng\s+\d+", low):
            return True
        return False

    for i in range(len(lines) - 1):
        a, b = lines[i], lines[i + 1]
        if abs(a.y_top - b.y_top) <= 2.0 and abs(a.y_bottom - b.y_bottom) <= 2.0:
            if _looks_number_only(a.text) and len(b.text.strip()) >= 3:
                merged = _mk_cand_from_lines(page, [a, b])
                if merged:
                    out.append(merged)
            elif _looks_number_only(b.text) and len(a.text.strip()) >= 3:
                merged = _mk_cand_from_lines(page, [b, a])
                if merged:
                    out.append(merged)

    return out


def build_joined_candidates(doc: fitz.Document, conf: _JOIN_CONF) -> Dict[int, List[Candidate]]:
    out: Dict[int, List[Candidate]] = {}
    for i in range(len(doc)):
        out[i] = page_joined_candidates(doc[i], conf)
    return out


# ===================== PDF CANDIDATE EXTRACTION =====================

def page_candidates(doc: fitz.Document, page: fitz.Page) -> List[Candidate]:
    is_toc_pg = _is_toc_page(page)
    d = page.get_text("dict")

    spans_all = []
    for b in d.get("blocks", []):
        for l in b.get("lines", []):
            for s in l.get("spans", []):
                spans_all.append(s)

    if spans_all:
        sizes = [s.get("size", 0.0) for s in spans_all]
        med = stats.median(sizes)
        p80 = stats.quantiles(sizes, n=5)[-1] if len(sizes) >= 5 else med
    else:
        med = 10.0
        p80 = 12.0

    cand: List[Candidate] = []
    all_lines, med_pg, p80_pg = _page_lines(page)
    indent_ref = _indent_ref(all_lines)

    for b in d.get("blocks", []):
        if "lines" not in b:
            continue
        for l in b.get("lines", []):
            spans = l.get("spans", [])
            if not spans:
                continue

            texts = [s.get("text", "") for s in spans]
            line_text_raw = "".join(texts).strip()
            if not line_text_raw:
                continue

            max_size = max(s.get("size", 0.0) for s in spans)
            any_bold = any(_bold_name_re.search(s.get("font", "")) for s in spans)

            xs: List[float] = []
            ys: List[float] = []
            for s in spans:
                bb = s.get("bbox", None)
                if bb:
                    l_, t_, r_, b_ = bb
                    xs += [l_, r_]
                    ys += [t_, b_]
            if not xs or not ys:
                continue
            bbox = (min(xs), min(ys), max(xs), max(ys))
            y_top, y_bottom = bbox[1], bbox[3]

            token, squash, nodiac_squash = to_token_and_variants(line_text_raw)
            num, title_core = canonical_numbering_from_text(line_text_raw)

            style_prominent = (
                (max_size >= p80) or (max_size >= med + 1.0) or any_bold
            )
            has_numbering = num is not None
            is_chapter_line = re.match(r"^ch[uư]ơng\s+", line_text_raw.lower())

            if not (has_numbering or style_prominent or is_chapter_line):
                continue

            is_toc_like = _is_toc_like_text(line_text_raw)

            # body likelihood etc.
            yb = y_bottom
            idx = 0
            for _i, _L in enumerate(all_lines):
                if abs(_L.y_bottom - yb) <= 1.5:
                    idx = _i
                    break
            has_para = _paragraph_after(all_lines, idx, med_pg)
            is_ind = (bbox[0] - (indent_ref or 0.0)) >= 24.0
            near_top = (y_top <= 200.0)
            style_prominent2 = (
                (max_size >= p80_pg) or any_bold or (max_size >= (med_pg + 1.0))
            )
            body_lik = 0.0
            if has_para:
                body_lik += 0.5
            if style_prominent2:
                body_lik += 0.3
            if near_top:
                body_lik += 0.1
            if is_ind:
                body_lik -= 0.25
            body_lik = max(0.0, min(1.0, body_lik))

            cand.append(
                Candidate(
                    page=page.number,
                    text_raw=line_text_raw,
                    text_token=token,
                    text_squash=squash,
                    text_nodiac_squash=nodiac_squash,
                    numbering=num,
                    title_core=title_core,
                    bbox=bbox,
                    y_top=y_top,
                    y_bottom=y_bottom,
                    font_size=max_size,
                    is_bold=any_bold,
                    is_on_toc_page=is_toc_pg,
                    is_toc_like_line=is_toc_like,
                    has_body_after=has_para,
                    is_indented=is_ind,
                    body_likelihood=body_lik,
                )
            )
    return cand


def build_candidates(doc: fitz.Document) -> Dict[int, List[Candidate]]:
    out: Dict[int, List[Candidate]] = {}
    for i in range(len(doc)):
        out[i] = page_candidates(doc, doc[i])
    return out


# ===================== MATCHING LOGIC =====================

@dataclass
class Scored:
    cand: Candidate
    score: float
    method: str


def score_match(anchor: Anchor, cand: Candidate) -> Scored:
    """
    Matching linh hoạt:
    - dùng numbering nếu có,
    - so khớp title với nhiều biến thể (strip 'Chương/Mục 1.2', bỏ dấu, squash...).
    """
    score = 0.0

    # Numbering score
    num_score = 0.0
    if anchor.numbering and cand.numbering:
        if cand.numbering == anchor.numbering:
            num_score = 0.6
        elif cand.numbering.startswith(anchor.numbering + "."):
            num_score = 0.5
        else:
            if "." not in anchor.numbering and "." not in cand.numbering:
                if anchor.numbering == cand.numbering:
                    num_score = 0.6
            else:
                num_score = 0.0
    elif anchor.numbering and not cand.numbering:
        num_score = 0.0
    else:
        num_score = 0.0

    # Title comparisons
    a_tok, a_sq, a_ndsq = to_token_and_variants(anchor.title_core)

    content_strict = fuzzy_ratio(a_tok, cand.text_token)
    content_relax = fuzzy_ratio(a_sq, cand.text_squash)
    content_raw = fuzzy_ratio_raw(a_ndsq, cand.text_nodiac_squash)

    # Numbering-tolerant comparisons (soft / hard stripping)
    cand_title_stripped_soft = _strip_structural_prefix_soft(cand.title_core)
    st_tok, st_sq, st_nd = to_token_and_variants(cand_title_stripped_soft)
    rA_soft = fuzzy_ratio(a_tok, st_tok)
    rB_soft = fuzzy_ratio(a_sq, st_sq)
    rC_soft = fuzzy_ratio_raw(a_ndsq, st_nd)

    cand_title_stripped_hard = _strip_structural_prefix_hard(cand.title_core)
    ht_tok, ht_sq, ht_nd = to_token_and_variants(cand_title_stripped_hard)
    rA_hard = fuzzy_ratio(a_tok, ht_tok)
    rB_hard = fuzzy_ratio(a_sq, ht_sq)
    rC_hard = fuzzy_ratio_raw(a_ndsq, ht_nd)

    content_strict = max(content_strict, rA_soft, rA_hard)
    content_relax = max(content_relax, rB_soft, rB_hard)
    content_raw = max(content_raw, rC_soft, rC_hard)

    # thêm channel: anchor.title_core vs cand.title_core
    ct_tok, ct_sq, ct_nd = to_token_and_variants(cand.title_core)
    cand_title_stripped = _strip_structural_prefix(cand.title_core)
    ct2_tok, ct2_sq, ct2_nd = to_token_and_variants(cand_title_stripped)

    rA_title2 = fuzzy_ratio(a_tok, ct2_tok)
    rB_title2 = fuzzy_ratio(a_sq, ct2_sq)
    rC_title2 = fuzzy_ratio_raw(a_ndsq, ct2_nd)

    content_strict = max(content_strict, rA_title2)
    content_relax = max(content_relax, rB_title2)
    content_raw = max(content_raw, rC_title2)

    content_strict_title = fuzzy_ratio(a_tok, ct_tok)
    content_relax_title = fuzzy_ratio(a_sq, ct_sq)
    content_raw_title = fuzzy_ratio_raw(a_ndsq, ct_nd)

    content_strict = max(content_strict, content_strict_title)
    content_relax = max(content_relax, content_relax_title)
    content_raw = max(content_raw, content_raw_title)

    # Style bonus
    style_bonus = 0.0
    if cand.is_bold:
        style_bonus += 0.03
    style_bonus += min(0.07, max(0.0, (cand.font_size - 10.0) * 0.01))

    noise_tokens = [
        "lời cam đoan",
        "mục lục",
        "danh mục hình",
        "danh mục bảng",
        "danh sách hình",
        "danh sách bảng",
        "danh sách thuật ngữ",
    ]
    if any(tok in cand.text_token.lower() for tok in noise_tokens):
        style_bonus -= 0.05

    # Ngưỡng và method tier
    if (anchor.numbering and num_score >= 0.5 and content_strict >= 0.85) or (
        not anchor.numbering and content_strict >= 0.90
    ):
        method_tier = "A_strict"
        score = num_score + 0.3 * content_strict + style_bonus
    elif (anchor.numbering and num_score >= 0.5 and content_relax >= 0.80) or (
        not anchor.numbering and content_relax >= 0.85
    ):
        method_tier = "B_relaxed"
        score = num_score + 0.3 * content_relax + style_bonus
    elif (anchor.numbering and num_score >= 0.5 and content_raw >= 0.75) or (
        not anchor.numbering and content_raw >= 0.80
    ):
        method_tier = "C_fallback"
        score = num_score + 0.3 * content_raw + style_bonus
    else:
        method_tier = "Z_weak"
        score = num_score * 0.8 + 0.2 * max(
            content_strict, content_relax, content_raw
        ) + style_bonus * 0.5

    content = max(content_strict, content_relax, content_raw)
    if (not anchor.numbering) and (content >= 0.90):
        score = max(score, 0.78 * content + style_bonus)

    return Scored(cand=cand, score=score, method=method_tier)


def infer_level(numbering: Optional[str]) -> int:
    if numbering:
        return len(numbering.split("."))
    return 1


def find_best_for_anchor(
    anchor: Anchor,
    cand_by_page: Dict[int, List[Candidate]],
    page_count: int,
    cand_by_page_joined: Optional[Dict[int, List[Candidate]]] = None,
    join_penalty: float = _JOIN_CONF.PENALTY,
) -> Optional[Scored]:
    """
    Tìm candidate tốt nhất cho 1 anchor, search quanh page_hint ±N trang.
    """
    pages_to_search: List[int] = []
    N = anchor.page_hint
    lvl = anchor.level if anchor.level is not None else infer_level(anchor.numbering)
    base = 20 if lvl == 1 else 10  # level 1 search rộng hơn

    for off in range(-base, base + 1):
        p = N + off
        if 0 <= p < page_count:
            pages_to_search.append(p)

    scored: List[Scored] = []
    for p in pages_to_search:
        for c in cand_by_page.get(p, []):
            if getattr(c, "is_on_toc_page", False) or getattr(
                c, "is_toc_like_line", False
            ):
                continue
            s = score_match(anchor, c)
            # distance penalty
            s = Scored(
                cand=s.cand,
                score=s.score - min(0.02 * abs(c.page - N), 0.20),
                method=s.method,
            )
            scored.append(s)

    if scored:
        best = max(scored, key=lambda x: x.score)
        if best.score >= 0.65:
            method = f"p{best.cand.page - N:+d}_{best.method}"
            return Scored(cand=best.cand, score=best.score, method=method)

    # thử fallback: joined candidates
    if cand_by_page_joined:
        scored2: List[Scored] = []
        for p in pages_to_search:
            for c in cand_by_page_joined.get(p, []):
                if getattr(c, "is_on_toc_page", False) or getattr(
                    c, "is_toc_like_line", False
                ):
                    continue
                s = score_match(anchor, c)
                s = Scored(
                    cand=s.cand,
                    score=s.score - join_penalty,
                    method=s.method + "_joined",
                )
                scored2.append(s)
        if scored2:
            best2 = max(scored2, key=lambda x: x.score)
            if best2.score >= 0.65:
                method = f"p{best2.cand.page - N:+d}_{best2.method}"
                return Scored(cand=best2.cand, score=best2.score, method=method)

    return None


def compute_sections(matches: List[MatchResult], doc: fitz.Document) -> None:
    """
    Tính page_end / y_boundary_end cho từng heading dựa trên heading cùng hoặc cao level tiếp theo.
    """
    matches.sort(key=lambda m: (m.page_start, m.y_boundary_start))
    for i, m in enumerate(matches):
        j = i + 1
        while j < len(matches) and matches[j].level > m.level:
            j += 1
        if j < len(matches):
            m.page_end = matches[j].page_start
            m.y_boundary_end = matches[j].y_boundary_start
        else:
            last_ix = len(doc) - 1
            m.page_end = last_ix
            m.y_boundary_end = doc[last_ix].rect.br.y


# ===================== TOC PARSING (line / dict / list) =====================

def parse_toc_line(line: str) -> Optional[Anchor]:
    """
    Parse 1 dòng TOC dạng: '1. Giới thiệu........... 3'
    → Anchor(numbering, title_core, page_hint, level, raw)
    """
    line = line.strip()
    if not line:
        return None

    m = _page_at_end_re.match(line)
    if not m:
        return None

    left, _, page_s = m.groups()
    try:
        page_hint_1based = int(page_s)
    except ValueError:
        return None

    text = left.strip(" .\t")

    if re.match(r"^ch[uư]ơng\s+\d+\.[^0-9]", text, re.IGNORECASE):
        parts = re.split(
            r"(ch[uư]ơng\s+\d+)\.", text, maxsplit=1, flags=re.IGNORECASE
        )
        if len(parts) >= 3:
            text = parts[1] + " " + parts[2]

    numbering, title_core = canonical_numbering_from_text(text)
    level = len(numbering.split(".")) if numbering else None

    return Anchor(
        numbering=numbering,
        title_core=title_core,
        page_hint=max(page_hint_1based - 1, 0),
        level=level,
        raw=line,
    )


# ===================== CLASS: HeadingSectionFinder =====================

class HeadingSectionFinder:
    """
    Class API tương thích bản cũ, nhưng dùng logic matching nâng cao.

    Dùng:
        finder = HeadingSectionFinder(debug=False)
        results = finder.extract_from_path(pdf_path, toc_items)

    Trong đó:
      - toc_items:
          * list[str] (mỗi string 1 dòng TOC),
          * list[dict] (title_core/title, numbering, page_hint/page, raw, ...),
          * hoặc path tới file .txt / .json
    """

    def __init__(
        self,
        debug: bool = False,
        join_conf: Optional[_JOIN_CONF] = None,
        join_penalty: Optional[float] = None,
    ):
        self.debug = debug
        self.join_conf = join_conf or _JOIN_CONF()
        self.join_penalty = (
            join_penalty if join_penalty is not None else self.join_conf.PENALTY
        )

    # ---------- TOC helpers ----------

    def _anchor_from_dict(self, obj: Dict[str, Any]) -> Optional[Anchor]:
        """
        Cho phép dict dạng:
          {"raw": "1. Giới thiệu ... 3"}
        hoặc đã có field đầy đủ: title_core/title, numbering, page_hint/page,...
        """
        if "raw" in obj and isinstance(obj["raw"], str):
            return parse_toc_line(obj["raw"])

        title = str(obj.get("title_core") or obj.get("title") or "").strip()
        numbering = obj.get("numbering")
        page_hint_1b = int(obj.get("page_hint", obj.get("page", 1)))

        if not title and obj.get("text"):
            return parse_toc_line(str(obj["text"]))

        if not title:
            return None

        if numbering is None:
            n_infer, title_core = canonical_numbering_from_text(title)
            numbering = n_infer
            title = title_core

        level = len(numbering.split(".")) if numbering else None
        raw_str = obj.get("raw") or f"{numbering or ''} {title} ... {page_hint_1b}"

        return Anchor(
            numbering=numbering,
            title_core=title,
            page_hint=max(page_hint_1b - 1, 0),
            level=level,
            raw=raw_str,
        )

    def _anchors_from_items(
        self, items: Iterable[Union[str, Dict[str, Any], Anchor]]
    ) -> List[Anchor]:
        anchors: List[Anchor] = []
        for it in items:
            if isinstance(it, Anchor):
                anchors.append(it)
                continue
            if isinstance(it, str):
                a = parse_toc_line(it)
            elif isinstance(it, dict):
                a = self._anchor_from_dict(it)
            else:
                a = None
            if a:
                anchors.append(a)
        return anchors

    def _parse_toc_file_to_items(self, path: str) -> List[Union[str, Dict[str, Any]]]:
        """
        Đọc file TOC:
          - .txt → list[str] (mỗi dòng 1 entry),
          - .json/.jsonl → list (string/dict).
        """
        if path.lower().endswith((".json", ".jsonl")):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data = [data]
            items: List[Union[str, Dict[str, Any]]] = []
            for it in data:
                if isinstance(it, (str, dict)):
                    items.append(it)
                else:
                    items.append(str(it))
            return items
        else:
            lines: List[str] = []
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        lines.append(line)
            return lines

    # ---------- Public entry points ----------

    def extract_from_path(
        self,
        pdf_path: str,
        toc: Union[str, List[Union[str, Dict[str, Any], Anchor]]],
    ) -> List[Dict[str, Any]]:
        """
        pdf_path: đường dẫn PDF.
        toc:
          - nếu là str → path tới .txt hoặc .json/.jsonl
          - nếu là list → list[str|dict|Anchor].
        """
        if isinstance(toc, str):
            toc_items = self._parse_toc_file_to_items(toc)
        else:
            toc_items = toc

        with fitz.open(pdf_path) as doc:
            return self._run_core(doc, toc_items)

    def extract_from_binary(
        self,
        pdf_bytes: bytes,
        toc_items: List[Union[str, Dict[str, Any], Anchor]],
    ) -> List[Dict[str, Any]]:
        """Dùng khi đã có pdf_bytes (upload) + list TOC."""
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            return self._run_core(doc, toc_items)

    def extract_from_path_with_list(
        self,
        pdf_path: str,
        toc_items: List[Union[str, Dict[str, Any], Anchor]],
    ) -> List[Dict[str, Any]]:
        """Alias cho extract_from_path khi TOC là list (giống bản cũ)."""
        with fitz.open(pdf_path) as doc:
            return self._run_core(doc, toc_items)

    def extract_from_stream(
        self,
        pdf_stream,
        toc_items: List[Union[str, Dict[str, Any], Anchor]],
    ) -> List[Dict[str, Any]]:
        """Dùng khi pdf_stream là file-like object (có .read())."""
        data = pdf_stream.read()
        return self.extract_from_binary(data, toc_items)

    # ---------- Core pipeline ----------

    def _run_core(
        self,
        doc: fitz.Document,
        toc_items: List[Union[str, Dict[str, Any], Anchor]],
    ) -> List[Dict[str, Any]]:
        anchors = self._anchors_from_items(toc_items)
        if not anchors:
            raise RuntimeError("No TOC anchors parsed. Check your TOC input.")

        if self.debug:
            print(f"Parsed {len(anchors)} TOC anchors:")
            for a in anchors:
                print(
                    f"  - Numbering: {a.numbering}, Title: {a.title_core}, Page hint: {a.page_hint + 1}"
                )

        cand_by_page = build_candidates(doc)
        cand_by_page_joined = build_joined_candidates(doc, self.join_conf)

        if self.debug:
            total_candidates = sum(len(cs) for cs in cand_by_page.values())
            print(
                f"\nFound {total_candidates} heading candidates across {len(doc)} pages"
            )

        matches: List[MatchResult] = []
        unmatched: List[Anchor] = []

        for idx, a in enumerate(anchors):
            best = find_best_for_anchor(
                a,
                cand_by_page,
                len(doc),
                cand_by_page_joined=cand_by_page_joined,
                join_penalty=self.join_penalty,
            )
            if not best:
                unmatched.append(a)
                if self.debug:
                    print(f"  Unmatched: {a.raw}")
                continue

            c = best.cand
            lvl = a.level if a.level is not None else infer_level(a.numbering)
            mr = MatchResult(
                level=lvl,
                numbering=a.numbering if a.numbering else c.numbering,
                title=a.title_core,
                title_raw=c.text_raw,
                page_start=c.page,
                bbox=(
                    float(c.bbox[0]),
                    float(c.bbox[1]),
                    float(c.bbox[2]),
                    float(c.bbox[3]),
                ),
                y_boundary_start=float(c.y_bottom),
                page_end=None,
                y_boundary_end=None,
                toc_ref={"page_hint": a.page_hint + 1, "toc_text": a.raw},
                match_score=float(round(best.score, 4)),
                match_method=best.method,
                style_features={
                    "font_size": float(round(c.font_size, 2)),
                    "is_bold": bool(c.is_bold),
                },
                section_id=f"sec-{(a.numbering or a.title_core)[:32].replace(' ', '_')}-{idx}",
            )
            matches.append(mr)

            if self.debug:
                print(
                    f"✓ Matched: {a.raw} -> Page {c.page + 1}, Score: {best.score:.3f}"
                )

        compute_sections(matches, doc)

        out: List[Dict[str, Any]] = []
        for m in matches:
            d = asdict(m)
            d["page_start"] = m.page_start + 1
            if m.page_end is not None:
                d["page_end"] = m.page_end + 1
            out.append(d)

        if self.debug and unmatched:
            print(f"\n  Warning: {len(unmatched)} TOC entries were not matched:")
            for a in unmatched:
                print(f"   - {a.raw}")

        return out
