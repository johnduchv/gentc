#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
heading_json_compat_v4_precision.py — legacy JSON fields + better positional accuracy

What’s new vs V3
- **Candidate gating like your ref script**: only keep lines that are (has numbering) OR (style-prominent via
  median/p80 font thresholds or bold) OR (starts with CHƯƠNG/CHUONG). This cuts body-text false positives →
  more accurate bbox/y positions.
- **Multi-line heading merge**: besides merging "number-only" + "title-only", also merge wrapped title lines
  directly below (same style, small vertical gap). y_boundary_start now lands at the *bottom of the whole heading block*.
- **RapidFuzz (optional)**: if installed, uses token-set/QRatio variants for stronger title similarity; gracefully
  falls back to difflib. Matching and JSON schema remain unchanged.
- **Keeps TOC-suppressor + legacy pre-pass ±1 page** to avoid matching the table of contents.

Usage
  python heading_json_compat_v4_precision.py \
    --pdf "D:/path/file.pdf" \
    --toc "D:/path/toc.txt" \
    --out "D:/path/out.json" \
    [--window 3] [--thr 0.86] [--strong-thr 0.93] [--debug]
"""
from __future__ import annotations

import argparse
import json
import re
import statistics as stats
import sys
import unicodedata as ud
from dataclasses import dataclass, asdict, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import fitz  # PyMuPDF
except Exception:
    print("[fatal] PyMuPDF (fitz) is required. pip install pymupdf", file=sys.stderr)
    raise

# Optional RapidFuzz for better similarity
try:
    from rapidfuzz import fuzz

    def _sim(a: str, b: str) -> float:
        # combine token_set_ratio and QRatio (scaled to 0..1)
        return max(fuzz.token_set_ratio(a, b), fuzz.QRatio(a, b)) / 100.0

except Exception:  # fallback
    from difflib import SequenceMatcher

    def _sim(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio()


NBSP = "\u00a0"
INVISIBLES = ["\u200b", "\u200c", "\u200d", "\ufeff"]

# ==========================
# Normalization helpers
# ==========================


def normalize_unicode(s: str) -> str:
    if not s:
        return s
    s = s.replace(NBSP, " ")
    for ch in INVISIBLES:
        s = s.replace(ch, "")
    return ud.normalize("NFKC", s)


def vn_key(s: str) -> str:
    if not s:
        return ""
    s = normalize_unicode(s)
    s = ud.normalize("NFD", s)
    s = "".join(ch for ch in s if ud.category(ch) != "Mn")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[-–—·•._]", "", s)
    return s.lower()


# ==========================
# TOC parsing (legacy-compatible)
# ==========================
@dataclass
class Anchor:
    numbering: Optional[str]
    title_core: str
    page_hint: int  # 0-based
    level: Optional[int]
    raw: str


TOC_TAIL = re.compile(r"^(?P<body>.*?)(?:[ .·•–\-]{3,}|…)?\s*(?P<page>\d+)\s*$")
TOC_HEAD = re.compile(
    r"^(?P<num>(?:CHƯƠNG\s+\d+|Chương\s+\d+|\d+(?:\.\d+)*))\s*[-–:]?\s*(?P<title>.+?)\s*$"
)


def infer_level_from_numbering(num: Optional[str]) -> Optional[int]:
    if not num:
        return None
    if num.upper().startswith("CHƯƠNG") or num.capitalize().startswith("Chương"):
        return 1
    return len(num.split("."))


def parse_toc_file(path: Path) -> List[Anchor]:
    anchors: List[Anchor] = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = raw.strip()
        if not s:
            continue
        m = TOC_TAIL.match(s)
        if not m:
            continue
        body = m.group("body").strip()
        page1 = int(m.group("page"))
        m2 = TOC_HEAD.match(body)
        if m2:
            num = m2.group("num").strip()
            title = m2.group("title").strip()
        else:
            num = None
            title = body
        title = re.sub(r"\s+", " ", title).strip()
        anchors.append(
            Anchor(num, title, max(0, page1 - 1), infer_level_from_numbering(num), raw)
        )
    return anchors


# ==========================
# PDF → candidates
# ==========================
@dataclass
class Candidate:
    page: int
    text_raw: str
    numbering: Optional[str]
    font_size: float
    y_center: float
    y_bottom: float
    bbox: Tuple[float, float, float, float]
    is_bold: bool
    is_toc_like: bool = False


PAT_NUM = re.compile(
    r"^(?P<num>(?:CH(?:Ư|U)ƠNG|CHUONG)\s*([IVXLCDM]+|\d+)|\d+(?:\.\d+)*)\s*[-–—:·\.]*\s*(?P<rest>.*)$",
    re.IGNORECASE,
)


def _detect_numbering(text: str) -> Tuple[Optional[str], str]:
    s = text.strip()
    m = PAT_NUM.match(s)
    if m:
        return m.group("num").strip(), m.group("rest").strip()
    return None, s


def _spans_text_bbox(
    spans,
) -> Tuple[str, float, float, float, Tuple[float, float, float, float], bool]:
    texts = [s.get("text", "").strip() for s in spans if s.get("text")]
    raw = " ".join(t for t in texts if t).strip()
    sizes = [float(s.get("size", 0.0)) for s in spans if s.get("size")]
    font = float(sum(sizes) / len(sizes)) if sizes else 0.0
    ycs = [(s["bbox"][1] + s["bbox"][3]) / 2.0 for s in spans if s.get("bbox")]
    y_center = float(sum(ycs) / len(ycs)) if ycs else 0.0
    xs0 = [s["bbox"][0] for s in spans if s.get("bbox")]
    ys0 = [s["bbox"][1] for s in spans if s.get("bbox")]
    xs1 = [s["bbox"][2] for s in spans if s.get("bbox")]
    ys1 = [s["bbox"][3] for s in spans if s.get("bbox")]
    bbox = (min(xs0), min(ys0), max(xs1), max(ys1)) if xs0 else (0.0, 0.0, 0.0, 0.0)
    y_bottom = bbox[3]
    is_bold = False
    for s in spans:
        try:
            if (s.get("flags", 0) & 2) or ("bold" in str(s.get("font", "")).lower()):
                is_bold = True
                break
        except Exception:
            pass
    return raw, font, y_center, y_bottom, bbox, is_bold


def _page_size_stats(page_dict: Dict[str, Any]) -> Tuple[float, float]:
    """Median and P80 of span font sizes on a page."""
    spans = []
    for b in page_dict.get("blocks", []):
        if b.get("type") != 0:
            continue
        for l in b.get("lines", []):
            spans.extend(l.get("spans", []))
    sizes = [float(s.get("size", 0.0)) for s in spans if s.get("size")]
    if not sizes:
        return 10.0, 12.0
    med = stats.median(sizes)
    p80 = stats.quantiles(sizes, n=5)[-1] if len(sizes) >= 5 else med
    return float(med), float(p80)


def page_candidates(doc, i: int) -> List[Candidate]:
    page = doc[i]
    data = page.get_text("dict")
    med, p80 = _page_size_stats(data)

    cands: List[Candidate] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            raw, fsize, ymid, ybot, bbox, is_bold = _spans_text_bbox(spans)
            if not raw:
                continue

            num, _ = _detect_numbering(raw)
            # style prominence gating similar to your script
            is_chapter_line = vn_key(raw).startswith("chuong")
            style_prominent = (fsize >= p80) or (fsize >= med + 1.0) or is_bold

            # Keep only plausible heading lines
            if not (num is not None or style_prominent or is_chapter_line):
                continue

            # Heuristic for TOC-like line detection
            is_toc_like = bool(
                re.search(r"\d{1,4}\s*$", raw)
                and (
                    ("..." in raw)
                    or ("·" in raw)
                    or ("•" in raw)
                    or ("–" in raw)
                    or ("—" in raw)
                    or ("---" in raw)
                )
            )

            cands.append(
                Candidate(i, raw, num, fsize, ymid, ybot, bbox, is_bold, is_toc_like)
            )

    # Merge (1) numbering-only line + title-only next line
    cands = _merge_number_plus_title(cands)
    # Merge (2) wrapped title lines just below with same style
    cands = _merge_wrapped_title_block(cands)
    return cands


def _merge_number_plus_title(cands: List[Candidate]) -> List[Candidate]:
    out: List[Candidate] = []
    i = 0
    only_num = re.compile(
        r"^\s*(?:(?:CH(?:Ư|U)ƠNG|CHUONG)\s*([IVXLCDM]+|\d+)|\d+(?:\.\d+)*)\s*$"
    )
    while i < len(cands):
        cur = cands[i]
        if only_num.match(cur.text_raw) and i + 1 < len(cands):
            nxt = cands[i + 1]
            if nxt.page == cur.page:
                merged = f"{cur.text_raw.strip()} {nxt.text_raw.strip()}".strip()
                num, _ = _detect_numbering(merged)
                x0 = min(cur.bbox[0], nxt.bbox[0])
                y0 = min(cur.bbox[1], nxt.bbox[1])
                x1 = max(cur.bbox[2], nxt.bbox[2])
                y1 = max(cur.bbox[3], nxt.bbox[3])
                out.append(
                    replace(
                        nxt,
                        text_raw=merged,
                        numbering=num,
                        bbox=(x0, y0, x1, y1),
                        y_bottom=y1,
                    )
                )
                i += 2
                continue
        out.append(cur)
        i += 1
    return out


def _merge_wrapped_title_block(cands: List[Candidate]) -> List[Candidate]:
    """If a heading title wraps to the next visual line(s), merge those lines into one block
    using font-size proximity and small vertical gap.
    """
    if not cands:
        return cands
    out: List[Candidate] = []
    i = 0
    while i < len(cands):
        base = cands[i]
        j = i + 1
        merged_bbox = list(base.bbox)
        merged_text = base.text_raw
        merged_yb = base.y_bottom
        while j < len(cands):
            nxt = cands[j]
            if nxt.page != base.page:
                break
            # same style (within 1.0pt) and boldness, and vertical gap small
            same_style = abs(nxt.font_size - base.font_size) <= 1.0 and (
                nxt.is_bold == base.is_bold
            )
            vgap = nxt.bbox[1] - merged_yb  # distance from last bottom to next top
            if (
                same_style
                and 0.0 <= vgap <= (1.5 * max(base.font_size, 1.0))
                and nxt.numbering is None
                and not nxt.is_toc_like
            ):
                merged_text = f"{merged_text} {nxt.text_raw}".strip()
                merged_bbox[0] = min(merged_bbox[0], nxt.bbox[0])
                merged_bbox[1] = min(merged_bbox[1], nxt.bbox[1])
                merged_bbox[2] = max(merged_bbox[2], nxt.bbox[2])
                merged_bbox[3] = max(merged_bbox[3], nxt.bbox[3])
                merged_yb = merged_bbox[3]
                j += 1
                continue
            break
        if j > i + 1:
            # we merged at least one extra line
            base = replace(
                base, text_raw=merged_text, bbox=tuple(merged_bbox), y_bottom=merged_yb
            )
        out.append(base)
        i = j
    return out


# ==========================
# Matching (legacy JSON fields preserved later)
# ==========================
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


@dataclass
class Scored:
    cand: Candidate
    score: float
    method: str


def _num_pattern(numbering: Optional[str]) -> Optional[re.Pattern]:
    if not numbering:
        return None
    num = numbering.strip()
    m = re.match(r"^(?:CH(?:Ư|U)ƠNG|CHUONG)\s*([IVXLCDM]+|\d+)$", num, re.IGNORECASE)
    core = m.group(1) if m else num
    pat1 = re.escape(num).replace(r"\.", r"[\.-–—·•]\\s*")
    pat2 = rf"(?:CH(?:Ư|U)ƠNG|CHUONG)\\s*{core}"
    try:
        return re.compile(rf"(?:{pat1}|{pat2})", re.IGNORECASE)
    except re.error:
        return None


def score_match(a: Anchor, c: Candidate, page_hint: int, toc_pages: set) -> Scored:
    title_sim = _sim(vn_key(a.title_core), vn_key(c.text_raw))
    score = float(title_sim)
    method = "T"

    num_re = _num_pattern(a.numbering)
    if num_re and num_re.search(c.text_raw):
        score += 0.05
        method = "T+N"

    if c.is_toc_like or c.page in toc_pages:
        score -= 0.25

    dist = abs(c.page - page_hint)
    if dist > 0:
        score -= min(0.02 * dist, 0.20)

    return Scored(c, score, method)


def find_best_for_anchor(
    a: Anchor,
    cand_by_page: Dict[int, List[Candidate]],
    page_count: int,
    window: int,
    thr: float,
    strong_thr: float,
    debug: bool,
    toc_pages: Optional[set] = None,
) -> Optional[Scored]:
    toc_pages = toc_pages or set()
    N = max(0, min(page_count - 1, a.page_hint))

    # Legacy pre-pass: ±1 pages, require numbering if present, skip TOC
    pages_legacy = [
        p
        for off in (-1, 0, 1)
        if 0 <= (p := N + off) < page_count and p not in toc_pages
    ]
    best_legacy: Optional[Scored] = None
    num_re = _num_pattern(a.numbering)
    for p in pages_legacy:
        for c in cand_by_page.get(p, []):
            if c.is_toc_like:
                continue
            if a.numbering and (not num_re or not num_re.search(c.text_raw)):
                continue
            sc = score_match(a, c, page_hint=N, toc_pages=toc_pages)
            if (best_legacy is None) or (sc.score > best_legacy.score):
                best_legacy = sc
    if best_legacy and best_legacy.score >= (thr - 0.03):
        if debug:
            d = best_legacy.cand.page - N
            print(
                f"[match-legacy] '{a.title_core[:60]}' hint={N+1} -> p{best_legacy.cand.page+1} Δ={d:+d} score={best_legacy.score:.3f} {best_legacy.method}"
            )
        return best_legacy

    # Window search
    pages = [
        p for off in range(-window, window + 1) if 0 <= (p := N + off) < page_count
    ]
    scored: List[Scored] = []
    for p in pages:
        for c in cand_by_page.get(p, []):
            scored.append(score_match(a, c, page_hint=N, toc_pages=toc_pages))
    best = max(scored, key=lambda x: x.score) if scored else None

    # Whole-doc fallback (skip TOC pages)
    if not best or best.score < thr:
        scored2: List[Scored] = []
        for p, lst in cand_by_page.items():
            if p in toc_pages:
                continue
            for c in lst:
                scored2.append(score_match(a, c, page_hint=N, toc_pages=toc_pages))
        if scored2:
            b2 = max(scored2, key=lambda x: x.score)
            if (not best) or (b2.score > best.score):
                best = b2

    if not best:
        if debug:
            print(f"[nohit] '{a.title_core}' hint={N+1}")
        return None

    if best.score >= thr or best.score >= strong_thr:
        if debug:
            d = best.cand.page - N
            print(
                f"[match] '{a.title_core[:60]}' hint={N+1} -> p{best.cand.page+1} Δ={d:+d} score={best.score:.3f} {best.method}"
            )
        return best

    if debug:
        print(f"[nohit] '{a.title_core[:60]}' hint={N+1} best={best.score:.3f}")
    return None


def estimate_global_delta(
    anchors: List[Anchor],
    cand_by_page: Dict[int, List[Candidate]],
    page_count: int,
    window: int = 10,
    debug: bool = False,
    toc_pages: Optional[set] = None,
) -> int:
    toc_pages = toc_pages or set()
    probes = [a for a in anchors if a.numbering and a.numbering.count(".") <= 1][:5]
    deltas: List[int] = []
    for a in probes:
        s = find_best_for_anchor(
            a,
            cand_by_page,
            page_count,
            window=window,
            thr=0.0,
            strong_thr=0.0,
            debug=False,
            toc_pages=toc_pages,
        )
        if s:
            deltas.append(s.cand.page - a.page_hint)
    if deltas:
        d = int(round(stats.median(deltas)))
        if debug:
            print(f"[delta] estimated global page shift = {d}")
        return d
    if anchors and min(a.page_hint for a in anchors) >= page_count:
        d = -min(a.page_hint for a in anchors)
        if debug:
            print(f"[delta] rebase to doc start = {d}")
        return d
    return 0


# ==========================
# Sectioning
# ==========================


def infer_level(numbering: Optional[str]) -> int:
    if numbering:
        if numbering.upper().startswith("CHƯƠNG") or numbering.capitalize().startswith(
            "Chương"
        ):
            return 1
        return len(numbering.split("."))
    return 1


def compute_sections(matches: List["MatchResult"], doc: fitz.Document) -> None:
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


# ==========================
# Orchestration (legacy JSON fields emission)
# ==========================


def run(
    pdf: Path,
    toc: Path,
    out: Path,
    window: int,
    thr: float,
    strong_thr: float,
    debug: bool,
) -> None:
    anchors = parse_toc_file(toc)
    if debug:
        print(f"Parsed {len(anchors)} TOC anchors")
        for a in anchors:
            print(
                f"  - Numbering: {a.numbering}, Title: {a.title_core}, Page: {a.page_hint + 1}"
            )

    doc = fitz.open(str(pdf))
    page_count = doc.page_count
    cand_by_page: Dict[int, List[Candidate]] = {
        p: page_candidates(doc, p) for p in range(page_count)
    }

    # Detect TOC pages to suppress matching there
    toc_pages = {
        p
        for p, lst in cand_by_page.items()
        if sum(1 for c in lst if getattr(c, "is_toc_like", False)) >= 5
    }
    for p, lst in cand_by_page.items():
        if any(
            "MỤC LỤC" in c.text_raw.upper() or "TABLE OF CONTENTS" in c.text_raw.upper()
            for c in lst
        ):
            toc_pages.add(p)

    delta = estimate_global_delta(
        anchors, cand_by_page, page_count, window=10, debug=debug, toc_pages=toc_pages
    )
    if delta:
        for a in anchors:
            a.page_hint = min(max(0, a.page_hint + delta), page_count - 1)

    matches: List["MatchResult"] = []
    unmatched: List[Anchor] = []

    for idx, a in enumerate(anchors):
        s = find_best_for_anchor(
            a, cand_by_page, page_count, window, thr, strong_thr, debug, toc_pages
        )
        if not s:
            unmatched.append(a)
            if debug:
                print(f"  Unmatched: {a.raw}")
            continue
        c = s.cand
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
            match_score=float(s.score),
            match_method=s.method,
            style_features={
                "font_size": float(c.font_size),
                "is_bold": bool(c.is_bold),
            },
            section_id=f"sec-{(a.numbering or a.title_core)[:32].replace(' ', '_')}-{idx}",
        )
        matches.append(mr)
        if debug:
            print(f"✓ Matched: {a.raw} -> Page {c.page + 1}, Score: {s.score:.3f}")

    compute_sections(matches, doc)

    def emit_legacy(m: "MatchResult") -> Dict[str, Any]:
        d: Dict[str, Any] = {}
        d["level"] = m.level
        d["numbering"] = m.numbering if m.numbering is not None else ""
        d["title"] = m.title
        d["title_raw"] = m.title_raw
        d["page_start"] = m.page_start + 1
        d["bbox"] = [
            float(m.bbox[0]),
            float(m.bbox[1]),
            float(m.bbox[2]),
            float(m.bbox[3]),
        ]
        d["y_boundary_start"] = float(m.y_boundary_start)
        d["page_end"] = (m.page_end + 1) if m.page_end is not None else None
        d["y_boundary_end"] = (
            float(m.y_boundary_end) if m.y_boundary_end is not None else None
        )
        # from toc_ref
        try:
            page_hint_val = m.toc_ref.get("page_hint")
        except Exception:
            page_hint_val = None
        d["page_hint"] = page_hint_val
        d["match_score"] = float(m.match_score)
        d["match_method"] = m.match_method
        fs = None
        ib = None
        try:
            fs = m.style_features.get("font_size")
            ib = m.style_features.get("is_bold")
        except Exception:
            pass
        d["font_size"] = float(fs) if fs is not None else None
        d["is_bold"] = bool(ib) if ib is not None else None
        d["section_id"] = m.section_id if m.section_id else ""
        return d

    out_list: List[Dict[str, Any]] = [emit_legacy(m) for m in matches]

    if debug and unmatched:
        print(f"\n  Warning: {len(unmatched)} TOC entries were not matched:")
        for a in unmatched:
            print(f"   - {a.raw}")

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(out_list, ensure_ascii=False, indent=2), encoding="utf-8")
    if debug:
        print(f"[done] matched={len(out_list)} → {out}")


def main():
    ap = argparse.ArgumentParser(
        description="TOC→PDF heading matcher (legacy JSON fields, precise y-boundaries)"
    )
    ap.add_argument("--pdf", required=True, type=Path)
    ap.add_argument("--toc", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--window", type=int, default=3)
    ap.add_argument("--thr", type=float, default=0.86)
    ap.add_argument("--strong-thr", type=float, default=0.93)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    run(
        args.pdf, args.toc, args.out, args.window, args.thr, args.strong_thr, args.debug
    )


if __name__ == "__main__":
    main()
