#!/usr/bin/env python3
"""
Fixed version: Match TOC headings to real PDF headings and produce section boundaries.
Fixes issue with Chapter 5 being missed due to numbering extraction bug.
"""
import json
import re
import unicodedata as ud
import math
import statistics as stats
from dataclasses import dataclass, asdict
from typing import List, Optional, Dict, Any, Tuple

try:
    from rapidfuzz import fuzz

    def fuzzy_ratio(a: str, b: str) -> float:
        return fuzz.token_set_ratio(a, b) / 100.0

    def fuzzy_ratio_raw(a: str, b: str) -> float:
        return fuzz.QRatio(a, b) / 100.0

except Exception:
    import difflib

    def fuzzy_ratio(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio()

    fuzzy_ratio_raw = fuzzy_ratio

import fitz  # PyMuPDF

# --------------------- Normalization helpers ---------------------

NBSP = "\u00a0"
INVISIBLES = ["\u200b", "\u200c", "\u200d", "\ufeff"]
DOTLIKE = r"[\.·•∙‧・⸱·]"

_ws_re = re.compile(r"\s+")
_hyphen_linebreak_re = re.compile(r"-\s*\n")
_num_sep_re = re.compile(r"\s*(?:" + DOTLIKE + r"|\-|\s)\s*")

# FIXED: More robust numbering extraction patterns
# Pattern 1: Standard chapter/section numbering (e.g., "Chương 5.", "5.1", "5.1.1")
_num_prefix_re = re.compile(
    r"^\s*(?:ch[uư]ơng|m[uư]c|section|§)?\s*(\d+(?:\s*(?:"
    + DOTLIKE
    + r"|\-|\s)\s*\d+)*)\s*\.?\s*",
    re.IGNORECASE,
)

# Pattern 2: Special case for "Chương X." format without subsequent numbering
_chapter_only_re = re.compile(
    r"^\s*(ch[uư]ơng|chapter)\s+(\d+)\s*\.?\s*",
    re.IGNORECASE,
)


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
    is_on_toc_page: bool = False
    is_toc_like_line: bool = False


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


# --------------------- Text normalization ---------------------


def normalize_unicode(s: str) -> str:
    if not s:
        return s
    s = s.replace(NBSP, " ")
    for ch in INVISIBLES:
        s = s.replace(ch, "")
    s = ud.normalize("NFKC", s)
    return s


_def_dot_sub_re = re.compile(DOTLIKE)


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
    FIXED: Better extraction of numbering from text.
    Handles cases like "Chương 5.Xây dựng AI" where period immediately follows number.
    """
    s0 = normalize_unicode(s)
    s1 = normalize_dots(s0)
    s1 = normalize_whitespace_keep_one(s1)

    # Check for chapter-only format first
    chapter_match = _chapter_only_re.search(s1)
    if chapter_match:
        num = chapter_match.group(2)
        title_core = s1[chapter_match.end() :].strip()
        # Handle case where title immediately follows dot (no space)
        if title_core.startswith("."):
            title_core = title_core[1:].strip()
        return num, title_core

    # Standard numbering extraction
    m = _num_prefix_re.search(s1)
    if m:
        raw_num = m.group(1)
        parts = [p for p in _num_sep_re.split(raw_num) if p]
        if parts:
            num = ".".join(parts)
            if num.endswith("."):
                num = num[:-1]
            title_core = s1[m.end() :].strip()
            # Handle case where title immediately follows dot
            if title_core.startswith("."):
                title_core = title_core[1:].strip()
            return num, title_core

    return None, s1


def _is_toc_like_text(s: str) -> bool:
    if not s:
        return False
    tail = s.strip()[-160:]
    import re as _re

    if not _re.search(r"\d+\s*$", tail):  # must end with page number
        return False
    if (
        "..." in tail
        or "·" in tail
        or "•" in tail
        or "---" in tail
        or "–" in tail
        or "—" in tail
    ):
        return True
    if _re.search(r"(?:\s?\.\s?){3,}\s*\d+$", tail):
        return True
    return False


def to_token_and_variants(s: str) -> Tuple[str, str, str]:
    s = normalize_unicode(s)
    s = normalize_dots(s)
    token = normalize_whitespace_keep_one(s).lower()
    squash = squash_spaces(token)
    nodiac_squash = squash_spaces(strip_diacritics(token))
    return token, squash, nodiac_squash


# --------------------- TOC parsing ---------------------

_page_at_end_re = re.compile(r"^(.*?)(\.{2,}|\s+)?(\d+)\s*$")


def parse_toc_line(line: str) -> Optional[Anchor]:
    """
    FIXED: Better handling of TOC lines, especially those with periods immediately after numbers.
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

    # Special handling for lines like "Chương 5.Xây dựng AI"
    # where the period is attached to the number
    if re.match(r"^ch[uư]ơng\s+\d+\.[^0-9]", text, re.IGNORECASE):
        # Split at the first period after the chapter number
        parts = re.split(r"(ch[uư]ơng\s+\d+)\.", text, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) >= 3:
            text = parts[1] + " " + parts[2]

    numbering, title_core = canonical_numbering_from_text(text)
    level = None
    if numbering:
        level = len(numbering.split("."))

    return Anchor(
        numbering=numbering,
        title_core=title_core,
        page_hint=max(page_hint_1based - 1, 0),
        level=level,
        raw=line,
    )


def parse_toc_file(path: str) -> List[Anchor]:
    anchors: List[Anchor] = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            a = parse_toc_line(line)
            if a:
                anchors.append(a)
    return anchors


# --------------------- PDF candidate extraction ---------------------

_bold_name_re = re.compile(r"bold", re.IGNORECASE)


def page_candidates(doc: fitz.Document, page: fitz.Page) -> List[Candidate]:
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

            xs = []
            ys = []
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

            # More relaxed criteria for candidates
            style_prominent = (max_size >= p80) or (max_size >= med + 1.0) or any_bold
            has_numbering = num is not None

            # FIXED: Also consider lines that start with "Chương" even without clear numbering
            is_chapter_line = re.match(r"^ch[uư]ơng\s+", line_text_raw.lower())

            if not (has_numbering or style_prominent or is_chapter_line):
                continue

            is_toc_like = _is_toc_like_text(line_text_raw)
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
                    is_on_toc_page=False,
                    is_toc_like_line=is_toc_like,
                )
            )
    return cand


def build_candidates(doc: fitz.Document) -> Dict[int, List[Candidate]]:
    out: Dict[int, List[Candidate]] = {}
    for i in range(len(doc)):
        out[i] = page_candidates(doc, doc[i])
    return out


# --------------------- Joined-line heading fallback (v2) ---------------------
from dataclasses import dataclass
from typing import Tuple

class _JOIN_CONF:
    MAX_GAP_PT: float = 48.0
    GAP_K_BY_SIZE: float = 0.40
    X_TOL_PT: float = 12.0
    SIZE_DELTA_PT: float = 1.0
    MAX_MERGED_LEN: int = 140
    OVERLAP_X_RATIO: float = 0.60
    TRY_THREE_LINES: bool = True
    PENALTY: float = 0.005

@dataclass
class _LineRec:
    text: str
    bbox: Tuple[float, float, float, float]
    y_top: float
    y_bottom: float
    font_size: float
    is_bold: bool

def _h_overlap_ratio(a, b) -> float:
    l1, t1, r1, b1 = a
    l2, t2, r2, b2 = b
    inter = max(0.0, min(r1, r2) - max(l1, l2))
    span = max((r1 - l1), (r2 - l2), 1e-6)
    return inter / span

def _page_lines(page: fitz.Page):
    d = page.get_text("dict")
    spans_all = []
    lines = []
    for b in d.get("blocks", []):
        for l in b.get("lines", []):
            spans = l.get("spans", [])
            if not spans:
                continue
            raw = "".join(s.get("text", "") for s in spans).strip()
            if not raw:
                continue
            xs, ys = [], []
            any_bold, max_size = False, 0.0
            for s in spans:
                max_size = max(max_size, s.get("size", 0.0))
                any_bold = any_bold or bool(_bold_name_re.search(s.get("font", "")))
                bb = s.get("bbox")
                if bb:
                    l_, t_, r_, b_ = bb
                    xs += [l_, r_]; ys += [t_, b_]
                spans_all.append(s)
            if not xs or not ys:
                continue
            lft, top, rgt, btm = min(xs), min(ys), max(xs), max(ys)
            lines.append(_LineRec(
                text=raw, bbox=(lft, top, rgt, btm),
                y_top=top, y_bottom=btm,
                font_size=max_size, is_bold=any_bold
            ))
    if spans_all:
        sizes = [s.get("size", 0.0) for s in spans_all]
        med = stats.median(sizes)
        p80 = stats.quantiles(sizes, n=5)[-1] if len(sizes) >= 5 else med
    else:
        med, p80 = 10.0, 12.0
    return lines, med, p80

def _looks_headingish(txt: str) -> bool:
    low = txt.lower()
    if re.match(r"^ch[uư]ơng\s+\w+", low): return True
    if re.match(r"^\d+(\.\d+)*\s", low): return True
    if re.match(r"^[ivxlcdm]+\s", low): return True
    return False

def _can_join_pair(a: _LineRec, b: _LineRec, med: float, p80: float, conf: _JOIN_CONF) -> bool:
    max_font = max(a.font_size, b.font_size)
    max_gap = max(conf.MAX_GAP_PT, conf.GAP_K_BY_SIZE * max_font + 1.5)
    gap = b.y_top - a.y_bottom
    if gap < -1 or gap > max_gap: return False
    ax, bx = a.bbox[0], b.bbox[0]
    ac = (a.bbox[0]+a.bbox[2])/2.0; bc = (b.bbox[0]+b.bbox[2])/2.0
    same_left = abs(ax - bx) <= conf.X_TOL_PT
    same_center = abs(ac - bc) <= conf.X_TOL_PT
    overlap_ok = _h_overlap_ratio(a.bbox, b.bbox) >= conf.OVERLAP_X_RATIO
    if not (same_left or same_center or overlap_ok): return False
    if abs(a.font_size - b.font_size) > conf.SIZE_DELTA_PT: return False
    prominent_a = (a.font_size >= p80) or (a.font_size >= med + 1.0) or a.is_bold
    prominent_b = (b.font_size >= p80) or (b.font_size >= med + 1.0) or b.is_bold
    if not (prominent_a or prominent_b): return False
    merged_len = len(normalize_whitespace_keep_one(a.text) + " " + normalize_whitespace_keep_one(b.text))
    if merged_len > conf.MAX_MERGED_LEN: return False
    return True

def _merge_text(*txts: str) -> str:
    return normalize_whitespace_keep_one(" ".join(t.strip() for t in txts if t and t.strip()))

def _mk_cand_from_lines(page: fitz.Page, lines):
    if not lines: return None
    merged_text = _merge_text(*[ln.text for ln in lines])
    if not merged_text: return None
    token, squash, nodiac_squash = to_token_and_variants(merged_text)
    num, title_core = canonical_numbering_from_text(merged_text)
    has_numbering = num is not None
    style_prominent = any(ln.is_bold for ln in lines) or max(ln.font_size for ln in lines) >= 12.0
    if not (has_numbering or _looks_headingish(merged_text) or style_prominent): return None
    lft = min(ln.bbox[0] for ln in lines); top = min(ln.bbox[1] for ln in lines)
    rgt = max(ln.bbox[2] for ln in lines); btm = max(ln.bbox[3] for ln in lines)
    return Candidate(
        page=page.number,
        text_raw=merged_text, text_token=token,
        text_squash=squash, text_nodiac_squash=nodiac_squash,
        numbering=num, title_core=title_core,
        bbox=(lft, top, rgt, btm), y_top=top, y_bottom=btm,
        font_size=max(ln.font_size for ln in lines),
        is_bold=any(ln.is_bold for ln in lines),
    )


def page_joined_candidates(page: fitz.Page, conf: _JOIN_CONF):
    """Tạo ứng viên ghép 2–3 dòng (fallback-only) + ghép ngang (number + title cùng dòng)."""
    lines, med, p80 = _page_lines(page)
    out = []
    # pair (vertical stacking)
    for i in range(len(lines)-1):
        a, b = lines[i], lines[i+1]
        if _can_join_pair(a, b, med, p80, conf):
            c = _mk_cand_from_lines(page, [a, b])
            if c: out.append(c)
    # triplet
    if conf.TRY_THREE_LINES and len(lines) >= 3:
        for i in range(len(lines)-2):
            a, b, c = lines[i], lines[i+1], lines[i+2]
            if _can_join_pair(a, b, med, p80, conf) and _can_join_pair(b, c, med, p80, conf):
                cd = _mk_cand_from_lines(page, [a, b, c])
                if cd: out.append(cd)
    # horizontal join: numbering + title on same baseline
    def _looks_number_only(t: str) -> bool:
        low = t.strip().lower()
        if re.fullmatch(r"\d+(\.\d+){0,3}", low): return True
        if re.fullmatch(r"ch[uư]ơng\s+\d+", low): return True
        return False
    for i in range(len(lines)-1):
        a, b = lines[i], lines[i+1]
        # same baseline (within 2pt)
        if abs(a.y_top - b.y_top) <= 2.0 and abs(a.y_bottom - b.y_bottom) <= 2.0:
            # ensure left token is numbering and right token is title
            if _looks_number_only(a.text) and (len(b.text.strip()) >= 3):
                merged = _mk_cand_from_lines(page, [a, b])
                if merged: out.append(merged)
            # also try inverted ordering
            elif _looks_number_only(b.text) and (len(a.text.strip()) >= 3):
                merged = _mk_cand_from_lines(page, [b, a])
                if merged: out.append(merged)
    return out
def build_joined_candidates(doc: fitz.Document, conf: _JOIN_CONF):
    out = {}
    for i in range(len(doc)):
        out[i] = page_joined_candidates(doc[i], conf)
    return out


# --------------------- Matching logic ---------------------


@dataclass
class Scored:
    cand: Candidate
    score: float
    method: str


def score_match(anchor: Anchor, cand: Candidate) -> Scored:
    """
    FIXED: More flexible matching, especially for chapter headings.
    """
    score = 0.0
    method_tier = ""

    # Numbering score
    num_score = 0.0
    if anchor.numbering and cand.numbering:
        if cand.numbering == anchor.numbering:
            num_score = 0.6
        elif cand.numbering.startswith(anchor.numbering + "."):
            num_score = 0.5
        else:
            # Check if they're both single numbers (like "5" matching "5")
            if "." not in anchor.numbering and "." not in cand.numbering:
                if anchor.numbering == cand.numbering:
                    num_score = 0.6
            else:
                num_score = 0.0
    elif anchor.numbering and not cand.numbering:
        num_score = 0.0
    elif not anchor.numbering:
        num_score = 0.0

    # Title comparisons
    a_tok, a_sq, a_ndsq = to_token_and_variants(anchor.title_core)

    # Calculate fuzzy ratios
    rA = fuzzy_ratio(a_tok, cand.text_token)
    rB = fuzzy_ratio(a_sq, cand.text_squash)
    rC = fuzzy_ratio_raw(a_ndsq, cand.text_nodiac_squash)

    # Style bonus
    style_bonus = 0.0
    if cand.is_bold:
        style_bonus += 0.03
    style_bonus += min(0.07, max(0.0, (cand.font_size - 10.0) * 0.01))

    # FIXED: More lenient thresholds for matching
    if (anchor.numbering and num_score >= 0.5 and rA >= 0.85) or (
        not anchor.numbering and rA >= 0.90
    ):
        method_tier = "A_strict"
        score = num_score + 0.3 * rA + style_bonus
    elif (anchor.numbering and num_score >= 0.5 and rB >= 0.80) or (
        not anchor.numbering and rB >= 0.85
    ):
        method_tier = "B_relaxed"
        score = num_score + 0.3 * rB + style_bonus
    elif (anchor.numbering and num_score >= 0.5 and rC >= 0.75) or (
        not anchor.numbering and rC >= 0.80
    ):
        method_tier = "C_fallback"
        score = num_score + 0.3 * rC + style_bonus
    else:
        method_tier = "Z_weak"
        score = num_score * 0.8 + 0.2 * max(rA, rB, rC) + style_bonus * 0.5

    return Scored(cand=cand, score=score, method=method_tier)


def find_best_for_anchor(
    anchor: Anchor,
    cand_by_page: Dict[int, List[Candidate]],
    page_count: int,
    cand_by_page_joined: Optional[Dict[int, List[Candidate]]] = None,
    join_penalty: float = _JOIN_CONF.PENALTY,
    _fallback_only_legacy: bool = False,
    _toc_pages: Optional[set] = None,
    _window_for_legacy: int = 10,
) -> Optional[Scored]:
    N = anchor.page_hint
    toc_pages = _toc_pages or set()
    # Legacy pre-pass: ±1, require numbering if anchor has numbering, skip TOC-like lines
    def _num_ok(a_num, text):
        if not a_num: return True
        import re as _re
        patt = _re.compile(_re.escape(a_num).replace(r"\.", r"[\.-–—·•]\s*"), _re.IGNORECASE)
        return bool(patt.search(text))
    best_legacy = None
    for off in (-1,0,1):
        p = N + off
        if p < 0 or p >= page_count or p in toc_pages: continue
        for c in cand_by_page.get(p, []):
            if getattr(c, "is_toc_like_line", False): continue
            if anchor.numbering and not _num_ok(anchor.numbering, c.text_raw): continue
            s = score_match(anchor, c)
            s = Scored(cand=s.cand, score=s.score - min(0.02*abs(c.page-N), 0.20), method=s.method)
            if (best_legacy is None) or (s.score > best_legacy.score):
                best_legacy = s
    if best_legacy:
        return Scored(cand=best_legacy.cand, score=best_legacy.score, method="legacy_"+best_legacy.method)
    if _fallback_only_legacy:
        return None

    # PASS-1: windowed (level-aware)
    lvl = anchor.level if anchor.level is not None else infer_level(anchor.numbering)
    base = 10 if lvl == 1 else 5
    base = max(base, _window_for_legacy)
    scored = []
    for off in range(-base, base+1):
        p = N + off
        if p < 0 or p >= page_count: continue
        for c in cand_by_page.get(p, []):
            if getattr(c, "is_toc_like_line", False): continue
            s = score_match(anchor, c)
            s = Scored(cand=s.cand, score=s.score - min(0.02*abs(c.page-N), 0.20), method=s.method)
            scored.append(s)
    if scored:
        best = max(scored, key=lambda x: x.score)
        if best.score >= 0.65:
            return Scored(cand=best.cand, score=best.score, method=f"p{best.cand.page - N:+d}_{best.method}")

    # PASS-2: whole-doc, skip TOC pages
    scored2 = []
    for p, lst in cand_by_page.items():
        if p in toc_pages: continue
        for c in lst:
            if getattr(c, "is_toc_like_line", False): continue
            s = score_match(anchor, c)
            s = Scored(cand=s.cand, score=s.score - min(0.02*abs(c.page-N), 0.20), method=s.method)
            scored2.append(s)
    if scored2:
        best2 = max(scored2, key=lambda x: x.score)
        if best2.score >= (0.65 if anchor.numbering else 0.25):
            return Scored(cand=best2.cand, score=best2.score, method=f"global_{best2.method}")

    return None


# --------------------- Section boundary
BOUNDARY_PAD_PT = 1.0  # padding (pt) for top-boundary inclusion


# --------------------- Section boundary
BOUNDARY_PAD_PT = 1.0  # padding (pt) for top-boundary inclusion


def infer_level(numbering: Optional[str]) -> int:
    if numbering:
        return len(numbering.split("."))
    return 1


def compute_sections(matches: List[MatchResult], doc: fitz.Document) -> None:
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


# --------------------- Debug mode ---------------------


def run_with_debug(
    pdf_path: str, toc_path: str, debug: bool = False
) -> List[Dict[str, Any]]:
    """Enhanced version with optional debug output"""
    anchors = parse_toc_file(toc_path)
    if not anchors:
        raise RuntimeError("No TOC anchors parsed. Check your TOC file format.")

    if debug:
        print(f"Parsed {len(anchors)} TOC anchors:")
        for a in anchors:
            print(
                f"  - Numbering: {a.numbering}, Title: {a.title_core}, Page: {a.page_hint + 1}"
            )

    doc = fitz.open(pdf_path)
    cand_by_page = build_candidates(doc)
    join_conf = _JOIN_CONF()
    cand_by_page_joined = build_joined_candidates(doc, join_conf)

    if debug:
        total_candidates = sum(len(cs) for cs in cand_by_page.values())
        print(f"\nFound {total_candidates} heading candidates across {len(doc)} pages")

    matches: List[MatchResult] = []
    unmatched: List[Anchor] = []

    for idx, a in enumerate(anchors):
        best = find_best_for_anchor(a, cand_by_page, len(doc), cand_by_page_joined=cand_by_page_joined)
        if not best:
            unmatched.append(a)
            if debug:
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

        if debug:
            print(f"✓ Matched: {a.raw} -> Page {c.page + 1}, Score: {best.score:.3f}")

    compute_sections(matches, doc)

    # Convert to output format
    out = []
    for m in matches:
        d = asdict(m)
        d["page_start"] = m.page_start + 1
        if m.page_end is not None:
            d["page_end"] = m.page_end + 1
        out.append(d)

    if debug and unmatched:
        print(f"\n  Warning: {len(unmatched)} TOC entries were not matched:")
        for a in unmatched:
            print(f"   - {a.raw}")

    return out


# --------------------- Main ---------------------


def run(pdf_path: str, toc_path: str) -> List[Dict[str, Any]]:
    return run_with_debug(pdf_path, toc_path, debug=False)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True, help="Path to input PDF")
    ap.add_argument(
        "--toc", required=True, help="Path to TOC text file (one line per heading)"
    )
    ap.add_argument(
        "--out",
        required=False,
        default=None,
        help="Path to output JSON (default: print)",
    )
    ap.add_argument("--debug", action="store_true", help="Enable debug output")
    ap.add_argument("--join-max-gap", type=float, default=_JOIN_CONF.MAX_GAP_PT, help="Max vertical gap for joining (pt).")
    ap.add_argument("--join-x-tol", type=float, default=_JOIN_CONF.X_TOL_PT, help="X alignment tolerance (pt).")
    ap.add_argument("--join-size-delta", type=float, default=_JOIN_CONF.SIZE_DELTA_PT, help="Font size delta allowed (pt).")
    ap.add_argument("--join-triplet", action="store_true", default=_JOIN_CONF.TRY_THREE_LINES, help="Allow joining 3 lines.")
    ap.add_argument("--boundary-pad", type=float, default=BOUNDARY_PAD_PT,
                        help="Padding (pt) subtracted from y_top for start/end boundaries (include heading line).")
    args = ap.parse_args()

    # Override boundary pad from CLI
    
    BOUNDARY_PAD_PT = args.boundary_pad

    # Override join config defaults
    _JOIN_CONF.MAX_GAP_PT = args.join_max_gap
    _JOIN_CONF.X_TOL_PT = args.join_x_tol
    _JOIN_CONF.SIZE_DELTA_PT = args.join_size_delta
    _JOIN_CONF.TRY_THREE_LINES = args.join_triplet

    results = run_with_debug(args.pdf, args.toc, debug=args.debug)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"Wrote {len(results)} headings -> {args.out}")
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2))


def detect_toc_pages(cand_by_page):
    toc_pages = set()
    for p, lst in cand_by_page.items():
        if sum(1 for c in lst if getattr(c, "is_toc_like_line", False)) >= 5:
            toc_pages.add(p)
        if any(("MỤC LỤC" in c.text_raw.upper()) or ("TABLE OF CONTENTS" in c.text_raw.upper()) for c in lst):
            toc_pages.add(p)
    return toc_pages

def estimate_global_delta(anchors, cand_by_page, page_count, window=10, debug=False, toc_pages=None):
    toc_pages = toc_pages or set()
    probes = [a for a in anchors if a.numbering and a.numbering.count('.') <= 1][:5]
    deltas = []
    for a in probes:
        s = find_best_for_anchor(a, cand_by_page, page_count, _fallback_only_legacy=True, _toc_pages=toc_pages, _window_for_legacy=window)
        if s:
            deltas.append(s.cand.page - a.page_hint)
    if deltas:
        import statistics as _st
        d = int(round(_st.median(deltas)))
        if debug:
            print(f"[delta] estimated global page delta = {d}")
        return d
    if anchors and min(a.page_hint for a in anchors) >= page_count:
        d = -min(a.page_hint for a in anchors)
        if debug:
            print(f"[delta] rebase to document start = {d}")
        return d
    return 0
