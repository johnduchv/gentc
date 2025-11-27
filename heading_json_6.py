#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
heading_json_improved.py

One-file, robust matcher: TOC (txt) → locate headings inside a PDF.

Key improvements vs. typical implementations:
- Robust TOC parsing (dot leaders, mixed spacing). 
- Vietnamese-friendly normalization (remove diacritics + collapse spaces) for matching.
- Candidate line building that PRESERVES spaces when joining spans.
- Merge "number-only" line + "title-only" line into a single candidate (common in PDFs).
- Matching in three passes: window around page_hint → whole document fallback → accept strong-title match even without numbering.
- Optional global rebase (delta) if PDF is a cut-out excerpt.
- Debug prints that explain *why* something didn’t match.

Usage
-----
python heading_json_improved.py \
  --pdf "D:/path/file.pdf" \
  --toc "D:/path/toc.txt" \
  --out "D:/path/out.json" \
  [--window 3] [--thr 0.86] [--strong-thr 0.93] [--debug]

Notes
-----
- Requires PyMuPDF (fitz): `pip install pymupdf`
- Pages in TXT are assumed 1-based; this script uses 0-based internally and writes 1-based to JSON.
- If your TXT already normalized titles (no spaces), matching still works due to vn_key().
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics as stats
import sys
import unicodedata
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    import fitz  # PyMuPDF
except Exception as e:  # pragma: no cover
    print("[fatal] PyMuPDF (fitz) is required. pip install pymupdf", file=sys.stderr)
    raise

# -----------------------------
# Text normalization helpers
# -----------------------------

def vn_key(s: str) -> str:
    """Lowercase, strip diacritics and collapse/remove spaces for robust matching."""
    if not s:
        return ""
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")  # drop diacritics
    s = re.sub(r"\s+", "", s)  # remove all spaces
    return s.lower()


def sim(a: str, b: str) -> float:
    return SequenceMatcher(None, vn_key(a), vn_key(b)).ratio()


# -----------------------------
# TOC parsing
# -----------------------------
@dataclass
class Anchor:
    numbering: Optional[str]
    title: str
    page_hint: int  # 0-based
    raw: str


def parse_toc_lines(path: Path) -> List[Anchor]:
    lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    anchors: List[Anchor] = []

    # Regex to grab trailing page number
    tail_re = re.compile(r"^(?P<body>.*?)(?:[ .·•–\-]{3,}|…)?\s*(?P<page>\d+)\s*$")
    # Numbering at start (Chapter or dotted levels)
    num_re = re.compile(r"^(?P<num>(?:CHƯƠNG\s+\d+|Chương\s+\d+|\d+(?:\.\d+)*))\s*[-–:]?\s*(?P<title>.+?)\s*$")

    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        m = tail_re.match(s)
        if not m:
            # If no page number at tail, skip
            continue
        body = m.group("body").strip()
        try:
            page_1b = int(m.group("page").strip())
        except ValueError:
            continue
        page0 = max(0, page_1b - 1)

        # Try to capture numbering and title
        m2 = num_re.match(body)
        if m2:
            numbering = m2.group("num").strip()
            title = m2.group("title").strip()
        else:
            numbering = None
            title = body.strip()

        # Normalize some weird dot-leaders variants if present in body
        title = re.sub(r"\s+", " ", title).strip()

        anchors.append(Anchor(numbering=numbering, title=title, page_hint=page0, raw=raw))

    return anchors


# -----------------------------
# PDF → Candidate lines (using PyMuPDF)
# -----------------------------
@dataclass
class Candidate:
    page: int  # 0-based
    text_raw: str
    numbering: Optional[str]
    font_size: float
    y_center: float
    is_toc_like: bool = False  # <-- THÊM TRƯỜNG NÀY


def _detect_numbering_from_text(text: str) -> Tuple[Optional[str], str]:
    """Return (numbering, title_core). Accept CHƯƠNG N or dotted levels at start.
    title_core is the text with numbering prefix removed.
    """
    s = text.strip()
    m = re.match(r"^(?P<num>(?:CHƯƠNG\s+\d+|Chương\s+\d+|\d+(?:\.\d+)*))\s*[-–:]?\s*(?P<rest>.*)$", s)
    if m:
        num = m.group("num").strip()
        rest = m.group("rest").strip()
        return num, rest
    return None, s


def page_candidates(doc, page_index: int) -> List[Candidate]:
    page = doc[page_index]
    data = page.get_text("dict")
    cands: List[Candidate] = []

    def spans_to_text(spans) -> Tuple[str, float, float]:
        # Join spans with a single space to preserve word boundaries
        texts = [s.get("text", "").strip() for s in spans if s.get("text")]
        text_raw = " ".join(t for t in texts if t).strip()
        # Avg font size + y-center for rough line grouping diagnostics
        sizes = [float(s.get("size", 0.0)) for s in spans if s.get("size")]
        y_centers = [(s["bbox"][1] + s["bbox"][3]) / 2.0 for s in spans if s.get("bbox") ]

        
        
        font_size = float(sum(sizes)/len(sizes)) if sizes else 0.0
        y_center = float(sum(y_centers)/len(y_centers)) if y_centers else 0.0
        return text_raw, font_size, y_center

    for block in data.get("blocks", []):
        if block.get("type") != 0:  # only text blocks
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            text_raw, fsize, ymid = spans_to_text(spans)
            if not text_raw:
                continue
            numbering, _title_core = _detect_numbering_from_text(text_raw)
            is_toc_like = bool(re.search(r'\d{1,4}\s*$', text_raw)) and (('...' in text_raw) or ('·' in text_raw) or ('•' in text_raw) or ('–' in text_raw) or ('—' in text_raw) or ('---' in text_raw))
            cands.append(Candidate(page=page_index, text_raw=text_raw, numbering=numbering,
                                   font_size=fsize, y_center=ymid, is_toc_like=is_toc_like))

    # Merge pattern: a line containing only numbering followed by a title-only line
    cands = _merge_split_number_title(cands)
    return cands


def _merge_split_number_title(cands: List[Candidate]) -> List[Candidate]:
    out: List[Candidate] = []
    i = 0
    only_num_re = re.compile(r"^\s*(?:CHƯƠNG\s+\d+|Chương\s+\d+|\d+(?:\.\d+)*)\s*$")
    while i < len(cands):
        cur = cands[i]
        if only_num_re.match(cur.text_raw):
            if i + 1 < len(cands):
                nxt = cands[i + 1]
                if nxt.page == cur.page:
                    # y proximity (same visual row) or very close lines
                    same_row = abs(nxt.y_center - cur.y_center) <= max(2.5, 0.12 * max(cur.font_size, 1))
                    if same_row or True:  # be permissive: many exporters split lines
                        merged_text = f"{cur.text_raw.strip()} {nxt.text_raw.strip()}".strip()
                        num, _ = _detect_numbering_from_text(merged_text)
                        out.append(replace(nxt, text_raw=merged_text, numbering=num))
                        i += 2
                        continue
        out.append(cur)
        i += 1
    return out


# -----------------------------
# Matching
# -----------------------------
@dataclass
class Scored:
    cand: Candidate
    score: float
    method: str


def _compile_num_fuzzy(numbering: Optional[str]) -> Optional[re.Pattern]:
    if not numbering:
        return None
    # Allow various punctuation between digits, and optional spaces
    pat = re.escape(numbering)
    pat = pat.replace(r"\.", r"[\.|\-–·•]\s*")
    try:
        return re.compile(r"\b" + pat + r"\b")
    except re.error:
        return None


def score_match(anchor: Anchor, cand: Candidate, page_hint: int, toc_pages: set) -> Scored:
    # Title similarity (dominant)
    title_sim = sim(anchor.title, cand.text_raw)
    score = title_sim
    method = "T"

    # Light bonus if numbering is visible in candidate text
    num_re = _compile_num_fuzzy(anchor.numbering)
    if num_re and num_re.search(cand.text_raw):
        score += 0.05
        method = "T+N"

    # Penalize TOC-like lines/pages to avoid matching the table of contents
    if cand.is_toc_like or cand.page in toc_pages:
        score -= 0.25

    # Penalize distance from page hint when falling back beyond the window
    dist = abs(cand.page - page_hint)
    if dist > 0:
        score -= min(0.02 * dist, 0.20)

    return Scored(cand=cand, score=score, method=method)


def find_best_for_anchor(anchor: Anchor,
                         cand_by_page: Dict[int, List[Candidate]],
                         page_count: int,
                         window: int = 3,
                         thr: float = 0.86,
                         strong_thr: float = 0.93,
                         debug: bool = False,
                         toc_pages: Optional[set] = None) -> Optional[Scored]:
    toc_pages = toc_pages or set()
    # PASS-1: search window around hint
    N = max(0, min(page_count - 1, anchor.page_hint))
    pages_window = [p for off in range(-window, window + 1)
                    if 0 <= (p := N + off) < page_count]

    # LEGACY PRE-PASS (strict-ish): only +/-1 pages around hint, require numbering if present, skip TOC
    pages_legacy = [p for off in (-1, 0, 1) if 0 <= (p := N + off) < page_count and p not in toc_pages]
    best_legacy: Optional[Scored] = None
    num_re = _compile_num_fuzzy(anchor.numbering)
    for p in pages_legacy:
        for c in cand_by_page.get(p, []):
            if c.is_toc_like:
                continue
            if anchor.numbering and (not num_re or not num_re.search(c.text_raw)):
                continue
            sc = score_match(anchor, c, page_hint=N, toc_pages=toc_pages)
            if (best_legacy is None) or (sc.score > best_legacy.score):
                best_legacy = sc
    if best_legacy and best_legacy.score >= (thr - 0.03):
        if debug:
            d = best_legacy.cand.page - N
            print(f"[match-legacy] '{anchor.title[:60]}' hint={N+1} -> p{best_legacy.cand.page+1} Δ={d:+d} score={best_legacy.score:.3f} {best_legacy.method}")
        return best_legacy

    scored: List[Scored] = []
    for p in pages_window:
        for c in cand_by_page.get(p, []):
            scored.append(score_match(anchor, c, page_hint=N, toc_pages=toc_pages))

    best = max(scored, key=lambda x: x.score) if scored else None

    # PASS-2: fallback → whole document if below threshold (skip TOC pages)
    if not best or best.score < thr:
        scored2: List[Scored] = []
        for p, cands in cand_by_page.items():
            if p in toc_pages:
                continue
            for c in cands:
                scored2.append(score_match(anchor, c, page_hint=N, toc_pages=toc_pages))
        if scored2:
            best2 = max(scored2, key=lambda x: x.score)
            if (not best) or (best2.score > best.score):
                best = best2

    if not best:
        if debug:
            print(f"[nohit] '{anchor.title}' hint={N+1} (no candidates)")
        return None

    if best.score >= thr or best.score >= strong_thr:
        if debug:
            d = best.cand.page - N
            print(f"[match] '{anchor.title[:60]}' hint={N+1} -> p{best.cand.page+1} Δ={d:+d} score={best.score:.3f} {best.method}")
        return best

    if debug:
        print(f"[nohit] '{anchor.title[:60]}' hint={N+1} best={best.score:.3f}")
    return None

    if best.score >= thr or best.score >= strong_thr:
        if debug:
            d = best.cand.page - N
            print(f"[match] '{anchor.title[:60]}' hint={N+1} -> p{best.cand.page+1} Δ={d:+d} score={best.score:.3f} {best.method}")
        return best

    if debug:
        print(f"[nohit] '{anchor.title[:60]}' hint={N+1} best={best.score:.3f}")
    return None


def estimate_global_delta(anchors: List[Anchor], cand_by_page: Dict[int, List[Candidate]], page_count: int,
                          window: int = 10, debug: bool = False) -> int:
    # Probe a few low-depth anchors (chapter / 1-level) to compute median delta
    probes = [a for a in anchors if a.numbering and a.numbering.count('.') <= 1][:5]
    deltas: List[int] = []
    for a in probes:
        s = find_best_for_anchor(a, cand_by_page, page_count, window=window, thr=0.0, strong_thr=0.0, debug=False)
        if s:
            deltas.append(s.cand.page - a.page_hint)
    if deltas:
        d = int(round(stats.median(deltas)))
        if debug:
            print(f"[delta] estimated global page delta = {d}")
        return d
    # Extra safety: if all hints exceed page_count, rebase to 0
    if anchors and min(a.page_hint for a in anchors) >= page_count:
        d = -min(a.page_hint for a in anchors)
        if debug:
            print(f"[delta] rebase to document start = {d}")
        return d
    return 0


# -----------------------------
# Main
# -----------------------------

def run(pdf_path: Path, toc_path: Path, out_path: Path, window: int, thr: float, strong_thr: float, debug: bool) -> None:
    # Parse TOC
    anchors = parse_toc_lines(toc_path)
    if debug:
        print(f"Parsed {len(anchors)} TOC anchors")
        for a in anchors[:10]:
            print(f"  - num={a.numbering!r}, title={a.title!r}, page_hint={a.page_hint+1}")

    if not anchors:
        print("[warn] No anchors parsed from TOC.")

    # Open PDF and build candidates per page
    doc = fitz.open(str(pdf_path))
    page_count = doc.page_count
    cand_by_page: Dict[int, List[Candidate]] = {}

    for p in range(page_count):
        cand_by_page[p] = page_candidates(doc, p)

    # Optional: Estimate delta and shift all hints
    # Detect TOC pages to suppress matching there
    toc_pages = {p for p, lst in cand_by_page.items() if sum(1 for c in lst if getattr(c, 'is_toc_like', False)) >= 5}
    for p, lst in cand_by_page.items():
        if any('MỤC LỤC' in c.text_raw.upper() or 'TABLE OF CONTENTS' in c.text_raw.upper() for c in lst):
            toc_pages.add(p)

    delta = estimate_global_delta(anchors, cand_by_page, page_count, window=10, debug=debug)
    if delta:
        for a in anchors:
            a.page_hint = min(max(0, a.page_hint + delta), page_count - 1)

    # Match
    matches = []
    unmatched = []
    for a in anchors:
        s = find_best_for_anchor(a, cand_by_page, page_count, window=window, thr=thr, strong_thr=strong_thr, debug=debug, toc_pages=toc_pages)
        if s:
            matches.append({
                "numbering": a.numbering,
                "title": a.title,
                "page": s.cand.page + 1,  # 1-based for output
                "matched_text": s.cand.text_raw,
                "score": round(s.score, 4),
                "method": s.method,
            })
        else:
            unmatched.append({
                "numbering": a.numbering,
                "title": a.title,
                "page_hint": a.page_hint + 1,
            })

    # Write JSON
    out = {
        "pdf": str(pdf_path),
        "toc": str(toc_path),
        "page_count": page_count,
        "matched": matches,
        "unmatched": unmatched,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    if debug:
        print(f"[done] matched={len(matches)} unmatched={len(unmatched)} → {out_path}")


def main():
    ap = argparse.ArgumentParser(description="Match TOC headings to PDF pages (robust)")
    ap.add_argument("--pdf", required=True, type=Path)
    ap.add_argument("--toc", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--window", type=int, default=3)
    ap.add_argument("--thr", type=float, default=0.86)
    ap.add_argument("--strong-thr", type=float, default=0.93)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    run(args.pdf, args.toc, args.out, args.window, args.thr, args.strong_thr, args.debug)


if __name__ == "__main__":
    main()
