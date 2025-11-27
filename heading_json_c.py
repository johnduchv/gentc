#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
heading_json_compat.py  (compat output)

Goal
----
Blend the robust matcher with the *original* JSON shape you likely used:
- Produce a **flat list** of headings with inferred **level** and **section boundaries**
- Fields (per item):
  {
    "numbering": str|None,
    "title": str,
    "level": int,              # inferred: CHƯƠNG -> 1; "2" -> 1; "2.1" -> 2; "2.1.3" -> 3, ...
    "page_start": int,         # 1-based page index where heading is found
    "page_end": int,           # inclusive 1-based end page (next.start-1, or doc_end)
    "page_hint": int,          # 1-based page from TOC (for debugging/trace)
    "bbox": [x0,y0,x1,y1],     # approx bbox of the matched text line (points)
    "matched_text": str,       # concatenated line content actually matched
    "score": float,            # matching score (0..1)
    "method": str              # "T" or "T+N"
  }

Improvements retained
- Join spans with spaces (preserve word boundaries)
- Merge split lines like: "1.1" + "Mô tả bối cảnh" → one candidate
- Vietnamese-friendly normalization (remove diacritics + no-space)
- 3-pass matching: window → whole-document fallback → strong-title accept
- Optional global page **delta** estimation (good for cut PDFs)
- Clear debug prints

Dependencies: PyMuPDF (`pip install pymupdf`)
"""
from __future__ import annotations

import argparse
import json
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
except Exception:
    print("[fatal] PyMuPDF (fitz) is required. pip install pymupdf", file=sys.stderr)
    raise

# ==========================
# Normalization helpers
# ==========================

def vn_key(s: str) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")  # drop diacritics
    s = re.sub(r"\s+", "", s)  # remove spaces
    return s.lower()


def sim(a: str, b: str) -> float:
    return SequenceMatcher(None, vn_key(a), vn_key(b)).ratio()


# ==========================
# TOC parsing
# ==========================
@dataclass
class Anchor:
    numbering: Optional[str]
    title: str
    page_hint0: int  # 0-based from TXT
    raw: str


TOC_TAIL = re.compile(r"^(?P<body>.*?)(?:[ .·•–\-]{3,}|…)?\s*(?P<page>\d+)\s*$")
TOC_HEAD = re.compile(r"^(?P<num>(?:CHƯƠNG\s+\d+|Chương\s+\d+|\d+(?:\.\d+)*))\s*[-–:]?\s*(?P<title>.+?)\s*$")


def parse_toc(path: Path) -> List[Anchor]:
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
        num = None
        title = body
        m2 = TOC_HEAD.match(body)
        if m2:
            num = m2.group("num").strip()
            title = m2.group("title").strip()
        title = re.sub(r"\s+", " ", title).strip()
        anchors.append(Anchor(num, title, max(0, page1 - 1), raw))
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
    bbox: Tuple[float, float, float, float]


def _detect_numbering(text: str) -> Tuple[Optional[str], str]:
    s = text.strip()
    m = re.match(r"^(?P<num>(?:CHƯƠNG\s+\d+|Chương\s+\d+|\d+(?:\.\d+)*))\s*[-–:]?\s*(?P<rest>.*)$", s)
    if m:
        return m.group("num").strip(), m.group("rest").strip()
    return None, s


def _spans_text_bbox(spans) -> Tuple[str, float, float, Tuple[float, float, float, float]]:
    texts = [s.get("text", "").strip() for s in spans if s.get("text")]
    raw = " ".join(t for t in texts if t).strip()  # preserve spaces
    sizes = [float(s.get("size", 0.0)) for s in spans if s.get("size")]
    font = float(sum(sizes)/len(sizes)) if sizes else 0.0
    ycs = [(s["bbox"][1] + s["bbox"][3]) / 2.0 for s in spans if s.get("bbox")]
    y_center = float(sum(ycs) / len(ycs)) if ycs else 0.0
    xs0 = [s["bbox"][0] for s in spans if s.get("bbox")]
    ys0 = [s["bbox"][1] for s in spans if s.get("bbox")]
    xs1 = [s["bbox"][2] for s in spans if s.get("bbox")]
    ys1 = [s["bbox"][3] for s in spans if s.get("bbox")]
    if xs0:
        bbox = (min(xs0), min(ys0), max(xs1), max(ys1))
    else:
        bbox = (0.0, 0.0, 0.0, 0.0)
    return raw, font, y_center, bbox


def page_candidates(doc, i: int) -> List[Candidate]:
    page = doc[i]
    data = page.get_text("dict")
    cands: List[Candidate] = []

    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            raw, fsize, ymid, bbox = _spans_text_bbox(spans)
            if not raw:
                continue
            num, _ = _detect_numbering(raw)
            cands.append(Candidate(i, raw, num, fsize, ymid, bbox))

    return _merge_number_plus_title(cands)


def _merge_number_plus_title(cands: List[Candidate]) -> List[Candidate]:
    out: List[Candidate] = []
    i = 0
    only_num = re.compile(r"^\s*(?:CHƯƠNG\s+\d+|Chương\s+\d+|\d+(?:\.\d+)*)\s*$")
    while i < len(cands):
        cur = cands[i]
        if only_num.match(cur.text_raw) and i + 1 < len(cands):
            nxt = cands[i + 1]
            if nxt.page == cur.page:
                merged = f"{cur.text_raw.strip()} {nxt.text_raw.strip()}".strip()
                num, _ = _detect_numbering(merged)
                x0 = min(cur.bbox[0], nxt.bbox[0]); y0 = min(cur.bbox[1], nxt.bbox[1])
                x1 = max(cur.bbox[2], nxt.bbox[2]); y1 = max(cur.bbox[3], nxt.bbox[3])
                out.append(replace(nxt, text_raw=merged, numbering=num, bbox=(x0,y0,x1,y1)))
                i += 2
                continue
        out.append(cur); i += 1
    return out


# ==========================
# Matching
# ==========================
@dataclass
class Scored:
    cand: Candidate
    score: float
    method: str


def _num_pattern(numbering: Optional[str]) -> Optional[re.Pattern]:
    if not numbering:
        return None
    pat = re.escape(numbering)
    pat = pat.replace(r"\.", r"[\.|\-–·•]\s*")
    try:
        return re.compile(r"\b" + pat + r"\b")
    except re.error:
        return None


def score_match(a: Anchor, c: Candidate) -> Scored:
    title_sim = sim(a.title, c.text_raw)
    score = title_sim
    method = "T"
    num_re = _num_pattern(a.numbering)
    if num_re and num_re.search(c.text_raw):
        score += 0.05
        method = "T+N"
    return Scored(c, score, method)


def find_best_for_anchor(a: Anchor, cand_by_page: Dict[int, List[Candidate]], page_count: int,
                         window: int, thr: float, strong_thr: float, debug: bool) -> Optional[Scored]:
    N = max(0, min(page_count - 1, a.page_hint0))
    pages = [p for off in range(-window, window + 1) if 0 <= (p := N + off) < page_count]

    scored: List[Scored] = []
    for p in pages:
        for c in cand_by_page.get(p, []):
            scored.append(score_match(a, c))
    best = max(scored, key=lambda x: x.score) if scored else None

    if not best or best.score < thr:
        scored2: List[Scored] = []
        for p, lst in cand_by_page.items():
            for c in lst:
                scored2.append(score_match(a, c))
        if scored2:
            b2 = max(scored2, key=lambda x: x.score)
            if (not best) or (b2.score > best.score):
                best = b2

    if not best:
        if debug:
            print(f"[nohit] '{a.title}' hint={N+1}")
        return None

    if best.score >= thr or best.score >= strong_thr:
        if debug:
            print(f"[match] '{a.title[:60]}' hint={N+1} -> p{best.cand.page+1} score={best.score:.3f} {best.method}")
        return best

    if debug:
        print(f"[nohit] '{a.title[:60]}' hint={N+1} best={best.score:.3f}")
    return None


def estimate_delta(anchors: List[Anchor], cand_by_page: Dict[int, List[Candidate]], page_count: int,
                   debug: bool) -> int:
    probes = [a for a in anchors if a.numbering and a.numbering.count('.') <= 1][:5]
    deltas: List[int] = []
    for a in probes:
        s = find_best_for_anchor(a, cand_by_page, page_count, window=10, thr=0.0, strong_thr=0.0, debug=False)
        if s:
            deltas.append(s.cand.page - a.page_hint0)
    if deltas:
        d = int(round(stats.median(deltas)))
        if debug:
            print(f"[delta] estimated global page shift = {d}")
        return d
    if anchors and min(a.page_hint0 for a in anchors) >= page_count:
        d = -min(a.page_hint0 for a in anchors)
        if debug:
            print(f"[delta] rebase to doc start = {d}")
        return d
    return 0


# ==========================
# Level inference & sections
# ==========================

def infer_level(numbering: Optional[str], title: str) -> int:
    if numbering:
        if numbering.upper().startswith("CHƯƠNG") or numbering.capitalize().startswith("Chương"):
            return 1
        if re.fullmatch(r"\d+", numbering):
            return 1
        return numbering.count(".") + 1
    return 1


def compute_sections(matched: List[Dict], page_count: int) -> List[Dict]:
    matched = sorted(matched, key=lambda x: (x["page_start"], x["level"]))
    for i in range(len(matched)):
        cur = matched[i]
        if i + 1 < len(matched):
            nxt = matched[i + 1]
            cur["page_end"] = max(cur["page_start"], nxt["page_start"] - 1)
        else:
            cur["page_end"] = page_count
    return matched


# ==========================
# Orchestration
# ==========================

def run(pdf: Path, toc: Path, out: Path, window: int, thr: float, strong_thr: float, debug: bool) -> None:
    anchors = parse_toc(toc)
    if debug:
        print(f"Parsed {len(anchors)} TOC anchors")
        for a in anchors[:12]:
            print(f"  - num={a.numbering!r} title={a.title!r} hint={a.page_hint0+1}")

    doc = fitz.open(str(pdf))
    page_count = doc.page_count
    cand_by_page: Dict[int, List[Candidate]] = {p: page_candidates(doc, p) for p in range(page_count)}

    delta = estimate_delta(anchors, cand_by_page, page_count, debug)
    if delta:
        for a in anchors:
            a.page_hint0 = min(max(0, a.page_hint0 + delta), page_count - 1)

    matched_items: List[Dict] = []
    for a in anchors:
        s = find_best_for_anchor(a, cand_by_page, page_count, window, thr, strong_thr, debug)
        if not s:
            continue
        level = infer_level(a.numbering, a.title)
        item = {
            "numbering": a.numbering,
            "title": a.title,
            "level": level,
            "page_start": s.cand.page + 1,
            "page_end": s.cand.page + 1,
            "page_hint": a.page_hint0 + 1,
            "bbox": [round(s.cand.bbox[0],2), round(s.cand.bbox[1],2), round(s.cand.bbox[2],2), round(s.cand.bbox[3],2)],
            "matched_text": s.cand.text_raw,
            "score": round(s.score, 4),
            "method": s.method,
        }
        matched_items.append(item)

    matched_items = compute_sections(matched_items, page_count)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(matched_items, ensure_ascii=False, indent=2), encoding="utf-8")
    if debug:
        print(f"[done] matched={len(matched_items)} → {out}")


def main():
    ap = argparse.ArgumentParser(description="TOC→PDF heading matcher (compat JSON)")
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
