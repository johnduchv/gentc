# -*- coding: utf-8 -*-
from __future__ import annotations

import re, json, argparse, unicodedata, difflib, statistics as stats
from dataclasses import dataclass, asdict
from typing import List, Tuple, Dict, Optional

import fitz  # PyMuPDF


# --------------------------- Text normalize helpers ---------------------------
def normalize_unicode(s: str) -> str:
    return unicodedata.normalize("NFC", s or "")


def strip_accents(s: str) -> str:
    if not s:
        return s
    nfkd = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalize_whitespace_keep_one(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def squash_no_space(s: str) -> str:
    return (s or "").replace(" ", "")


def normalize_dots(s: str) -> str:
    # Collapse dotted leaders like ". . . . 12" -> ".... 12"
    return re.sub(
        r"(?:\.\s*){2,}",
        lambda m: "." * (len(re.findall(r"\.", m.group(0))) or 3),
        s or "",
    )


def to_token_and_variants(text: str):
    t = normalize_whitespace_keep_one(normalize_unicode(text)).lower()
    s1 = squash_no_space(t)
    s2 = squash_no_space(strip_accents(t))
    return t, s1, s2


def fuzzy_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def fuzzy_ratio_raw(a: str, b: str) -> float:
    return fuzzy_ratio(a, b)


# --------------------------- Numbering parsing ---------------------------
ROMAN_MAP = {
    "m": 1000,
    "cm": 900,
    "d": 500,
    "cd": 400,
    "c": 100,
    "xc": 90,
    "l": 50,
    "xl": 40,
    "x": 10,
    "ix": 9,
    "v": 5,
    "iv": 4,
    "i": 1,
}


def roman_to_int(s: str) -> Optional[int]:
    s = (s or "").lower()
    i, num = 0, 0
    while i < len(s):
        if i + 1 < len(s) and s[i : i + 2] in ROMAN_MAP:
            num += ROMAN_MAP[s[i : i + 2]]
            i += 2
        elif s[i] in ROMAN_MAP:
            num += ROMAN_MAP[s[i]]
            i += 1
        else:
            return None
    return num if num > 0 else None


def canonical_numbering_from_text(txt: str) -> tuple[Optional[str], str]:
    """Return (numbering, title_core). Examples:
    'Chương 3: Đặt vấn đề' -> ('3', 'Đặt vấn đề')
    '3.2.1 Mục tiêu'       -> ('3.2.1', 'Mục tiêu')
    'Đặt vấn đề'           -> (None, 'Đặt vấn đề')
    """
    s = normalize_whitespace_keep_one(normalize_unicode(txt))

    # Chương/Chapter/Phần/Part/Section + Roman/Arabic + optional punctuation + rest
    m = re.match(
        r"(?i)^(ch[uư]ơng|chapter|ph[aầ]n|part|section)\s+([0-9ivxlcdm]+)\s*[\.:/-]?\s*(.*)$",
        s,
    )
    if m:
        g = m.group(2)
        rest = m.group(3).strip()
        if g.isdigit():
            return g, (rest or s)
        val = roman_to_int(g)
        if val is not None:
            return str(val), (rest or s)

    # Leading numbering like "3", "3.2.1", "2.1."
    m = re.match(r"^\s*((?:\d+\.)*\d+)\.?\s+(.*)$", s)
    if m:
        return m.group(1), m.group(2).strip() or s

    return None, s


# Chapter prefix removal for comparisons when TOC lacks the prefix
_CHAPTER_PREFIX_RE = re.compile(
    r"^\s*(ch[uư]ơng|chapter|ph[aầ]n|part|section)\s+([0-9ivxlcdm]+)\s*[\.:/-]?\s*",
    re.IGNORECASE,
)


def strip_chapter_prefix(s: str) -> str:
    s = normalize_unicode(s)
    s = normalize_dots(s)
    s = normalize_whitespace_keep_one(s)
    return _CHAPTER_PREFIX_RE.sub("", s).strip()


# --------------------------- Data classes ---------------------------
@dataclass
class Anchor:
    raw: str
    numbering: Optional[str]
    title_core: str
    page_hint: int
    level: Optional[int] = None


@dataclass
class Candidate:
    page: int
    text_raw: str
    text_token: str
    text_squash: str
    text_nodiac_squash: str
    numbering: Optional[str]
    title_core: str
    bbox: tuple[float, float, float, float]
    y_top: float
    y_bottom: float
    font_size: float
    is_bold: bool


@dataclass
class Scored:
    cand: Candidate
    score: float
    method: str


@dataclass
class MatchResult:
    level: int
    numbering: Optional[str]
    title: str
    title_raw: str
    page_start: int
    bbox: tuple[float, float, float, float]
    y_boundary_start: float
    page_end: int
    y_boundary_end: float
    toc_ref: Dict[str, object]
    match_score: float
    match_method: str
    style_features: Dict[str, object]
    section_id: str


# --------------------------- TOC parsing ---------------------------
def parse_toc_file(path: str) -> List[Anchor]:
    anchors = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            raw = line.strip()
            if not raw:
                continue
            # normalize dotted leaders
            core = normalize_dots(raw)
            # trailing page number
            page = None
            m = re.search(r"(\d+)\s*$", core)
            if m:
                page = int(m.group(1))
                core = core[: m.start()].rstrip(". ").strip()
            else:
                page = 1
            # remove trailing dotted leaders
            core = re.sub(r"\.\s*\.\s*\.+$", "", core).strip()

            # derive numbering & title_core (TOC here may *not* include chapter prefix)
            num, title_core = canonical_numbering_from_text(core)
            title_core = normalize_whitespace_keep_one(title_core)  # keep spaces

            level = len(num.split(".")) if num else None
            anchors.append(
                Anchor(
                    raw=core,
                    numbering=num,
                    title_core=title_core,
                    page_hint=max(0, page - 1),
                    level=level,
                )
            )
    return anchors


# --------------------------- Candidate extraction ---------------------------
_bold_name_re = re.compile(r"bold|black|heavy|medium|demi", re.I)


def _page_lines(page: fitz.Page):
    d = page.get_text("dict")
    spans_all = []
    lines = []
    for b in d.get("blocks", []):
        for l in b.get("lines", []):
            spans = l.get("spans", [])
            if not spans:
                continue
            text = "".join(s.get("text", "") for s in spans).strip()
            if not text:
                continue
            xs, ys, any_bold, max_size = [], [], False, 0.0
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
            lines.append((text, (lft, top, rgt, btm), max_size, any_bold))
    if spans_all:
        sizes = [s.get("size", 0.0) for s in spans_all]
        med = stats.median(sizes) if sizes else 10.0
        p80 = stats.quantiles(sizes, n=5)[-1] if len(sizes) >= 5 else med
    else:
        med, p80 = 10.0, 12.0
    return lines, med, p80


def page_candidates(page: fitz.Page) -> List[Candidate]:
    page_num = page.number
    lines, med, p80 = _page_lines(page)
    out: List[Candidate] = []
    for text, bbox, size, bold in lines:
        token, squash, nodiac = to_token_and_variants(text)
        num, title_core = canonical_numbering_from_text(text)
        out.append(
            Candidate(
                page=page_num,
                text_raw=text,
                text_token=token,
                text_squash=squash,
                text_nodiac_squash=nodiac,
                numbering=num,
                title_core=title_core,
                bbox=bbox,
                y_top=bbox[1],
                y_bottom=bbox[3],
                font_size=size,
                is_bold=bold,
            )
        )
    return out


def build_candidates(doc: fitz.Document) -> Dict[int, List[Candidate]]:
    out: Dict[int, List[Candidate]] = {}
    for i in range(len(doc)):
        out[i] = page_candidates(doc[i])
    return out


# --------------------------- Matching ---------------------------
def infer_level(numbering: Optional[str]) -> int:
    return len(numbering.split(".")) if numbering else 1


def score_match(anchor: Anchor, cand: Candidate) -> Scored:
    score = 0.0
    method_tier = ""

    # numbering score (mostly 0 for this case because TOC lacks numbering)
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
    elif not anchor.numbering:
        num_score = 0.0

    # Anchor variants (TOC title text)
    a_tok, a_sq, a_ndsq = to_token_and_variants(anchor.title_core)

    # Candidate variants
    #  - full line
    c_tok_full = cand.text_token
    c_sq_full = cand.text_squash
    c_nd_full = cand.text_nodiac_squash
    #  - title_core (already stripped numbering / 'Chương N')
    t_tok, t_sq, t_nd = to_token_and_variants(cand.title_core)
    #  - drop chapter prefix from full line (robust against imperfect canonical split)
    drop_tok, drop_sq, drop_nd = to_token_and_variants(
        strip_chapter_prefix(cand.text_raw)
    )

    rA = max(
        fuzzy_ratio(a_tok, c_tok_full),
        fuzzy_ratio(a_tok, t_tok),
        fuzzy_ratio(a_tok, drop_tok),
    )

    rB = max(
        fuzzy_ratio(a_sq, c_sq_full),
        fuzzy_ratio(a_sq, t_sq),
        fuzzy_ratio(a_sq, drop_sq),
    )

    rC = max(
        fuzzy_ratio_raw(a_ndsq, c_nd_full),
        fuzzy_ratio_raw(a_ndsq, t_nd),
        fuzzy_ratio_raw(a_ndsq, drop_nd),
    )

    # style bonus (small)
    style_bonus = 0.0
    if cand.is_bold:
        style_bonus += 0.03
    if cand.font_size >= 14.0:
        style_bonus += 0.05
    if cand.font_size >= 17.0:
        style_bonus += 0.05

    # tiers (giữ nguyên ngưỡng quen thuộc)
    if (anchor.numbering and num_score >= 0.6 and rA >= 0.88) or (
        not anchor.numbering and rA >= 0.93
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
    page_window: int,
    min_score: float,
) -> Optional[Scored]:
    pages_to_search = []
    N = anchor.page_hint
    for off in range(-page_window, page_window + 1):
        p = N + off
        if 0 <= p < page_count:
            pages_to_search.append(p)

    scored = []
    for p in pages_to_search:
        for c in cand_by_page.get(p, []):
            scored.append(score_match(anchor, c))

    if not scored:
        return None

    best = max(scored, key=lambda x: x.score)
    if best.score >= min_score:
        method = f"p{best.cand.page - N:+d}_{best.method}"
        return Scored(cand=best.cand, score=best.score, method=method)
    return None


# --------------------------- Runner ---------------------------
def run(
    pdf_path: str,
    toc_path: str,
    page_window: int = 3,
    min_score: float = 0.65,
    debug: bool = False,
) -> List[Dict]:
    anchors = parse_toc_file(toc_path)
    if debug:
        print(f"Parsed {len(anchors)} TOC lines.")
        for a in anchors[:10]:
            print(
                "  TOC:", a.page_hint + 1, "→", a.title_core, "(num:", a.numbering, ")"
            )

    doc = fitz.open(pdf_path)
    cand_by_page = build_candidates(doc)

    matches: List[MatchResult] = []
    for a in anchors:
        best = find_best_for_anchor(
            a, cand_by_page, len(doc), page_window=page_window, min_score=min_score
        )
        if not best:
            if debug:
                print("Unmatched:", a.page_hint + 1, "→", a.raw)
            continue
        c = best.cand
        lvl = a.level if a.level is not None else infer_level(a.numbering)
        mr = MatchResult(
            level=lvl or 1,
            numbering=a.numbering,
            title=a.title_core,
            title_raw=a.raw,
            page_start=c.page,
            bbox=c.bbox,
            y_boundary_start=c.y_bottom,  # placeholder; script này tập trung vào matching
            page_end=c.page,
            y_boundary_end=c.y_bottom,
            toc_ref={"page_hint": a.page_hint, "toc_text": a.raw},
            match_score=round(best.score, 4),
            match_method=best.method,
            style_features={
                "font_size": round(c.font_size, 2),
                "is_bold": bool(c.is_bold),
            },
            section_id=f"sec-{(a.numbering or 'x').replace('.', '-')}-{c.page}",
        )
        matches.append(mr)
        if debug:
            print(
                f"✓ {a.page_hint+1} → Page {c.page+1} | score={best.score:.3f} | {a.title_core}  ||  cand: {c.text_raw[:80]}"
            )

    return [asdict(m) for m in matches]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True, help="Path to input PDF")
    ap.add_argument("--toc", required=True, help="Path to TOC text file")
    ap.add_argument(
        "--out", required=False, default=None, help="Output JSON path (default: print)"
    )
    ap.add_argument(
        "--page-window",
        type=int,
        default=3,
        help="± window of pages to search around TOC hint",
    )
    ap.add_argument(
        "--min-score", type=float, default=0.65, help="Minimum score to accept a match"
    )
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    results = run(
        args.pdf,
        args.toc,
        page_window=args.page_window,
        min_score=args.min_score,
        debug=args.debug,
    )
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"Wrote {len(results)} matches -> {args.out}")
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
