#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Heading Json – Harmonized (legacy-compatible)

Mục tiêu: HÒA HỢP giữa **file gốc** và **file cải tiến**:
- Dùng thuật toán matching mới (TOC-suppressor, merge số + tiêu đề, window/fallback,…)
- **NHƯNG** xuất ra **cùng cách tính hình học (geometry)** và **cùng tên trường** như file gốc,
  để khi chạy hai file, các con số (page_start/page_end/y_boundary_*) **khớp nhau**.

Điểm chính:
1) Parser TOC chịu được “Chương N.” (có dấu chấm), nuốt ký tự dẫn đầu ở tiêu đề (., -, –, —, : …).
2) Candidate builder giữ **khoảng trắng** khi join spans; tính **bbox hợp nhất** theo span.
3) Merge “number-only” + “title-only” → chỉ khi cùng hàng/gần nhau theo Y để tránh merge sai.
4) Matching:
   - Tham số: `--toc-mode {on,penalize,off}`, `--toc-penalty`, `--window`, `--thr`, `--strong-thr`.
   - Bonus numbering (T+N) = +0.10; phạt TOC thấp (0.15) và **bỏ phạt** nếu gần page_hint và có numbering.
   - Pre-pass ±1 trang yêu cầu numbering (mô phỏng “p+0_A_strict”);
     nếu qua window thì gán “p+0_B_relaxed” khi numbering có nhưng không thuộc pre-pass.
5) **Hàm hình học thống nhất** `compute_legacy_geometry()`:
   - `page_start`  = trang của heading (1-based)
   - `page_end`    = trang của heading kế tiếp (1-based) nếu heading kế tiếp khác trang; nếu cùng trang thì giữ `page_end = page_start`.
   - `y_boundary_start` = đáy (y2) của bbox heading hiện tại
   - `y_boundary_end`   = đáy (y2) của bbox heading kế tiếp **nếu cùng trang**; nếu khác trang thì bằng chiều cao trang (cuối trang hiện tại).
   - **Không làm tròn** (giữ float gốc); có thể ép format bằng `--round N`.
6) **Schema xuất**:
   - Mặc định: **danh sách legacy** (mô phỏng file gốc) – mỗi phần tử có đầy đủ trường quen thuộc.
   - `--emit-compat-wrapper` sẽ xuất kiểu wrapper { pdf, toc, page_count, matched[], unmatched[] } (kiểu file mới),
     nhưng mỗi phần tử `matched[]` chứa thêm trường `legacy` (các trường giống file gốc) để downstream dùng chung.

Cách chạy khuyến nghị (để cho ra kết quả “khớp” với file gốc):
  python heading_json_harmonized.py \
    --pdf "D:/in.pdf" \
    --toc "D:/toc.txt" \
    --out "D:/out.json" \
    --window 3 --thr 0.82 --strong-thr 0.93 \
    --toc-mode penalize --toc-penalty 0.15 --toc-min-lines 8 \
    --prefer-numbering-radius 1 --round -1 --debug

Nếu cần JSON wrapper tương thích file mới:
  ... --emit-compat-wrapper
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
except Exception as e:  # pragma: no cover
    print("[fatal] PyMuPDF (fitz) is required. pip install pymupdf", file=sys.stderr)
    raise

# =============================
# Normalization & helpers
# =============================


def vn_key(s: str) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")  # drop diacritics
    s = re.sub(r"\s+", "", s)  # remove spaces
    s = re.sub(r"[^\w]", "", s)  # drop punctuation
    return s.lower()


def sim(a: str, b: str) -> float:
    return SequenceMatcher(None, vn_key(a), vn_key(b)).ratio()


def strip_leading_punct(s: str) -> str:
    return re.sub(r"^[\.;,:\-–—\u2022\u00B7]+", "", s or "").strip()


# =============================
# TOC parsing
# =============================
@dataclass
class Anchor:
    numbering: Optional[str]
    title: str
    page_hint: int  # 0-based
    raw: str


def parse_toc_lines(path: Path) -> List[Anchor]:
    lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
    anchors: List[Anchor] = []

    tail_re = re.compile(r"^(?P<body>.*?)(?:[ .·•–\-]{3,}|…)?\s*(?P<page>\d+)\s*$")
    num_re = re.compile(
        r"^(?P<num>(?:CH(?:Ư|U)ƠNG\s+\d+\.?|Ch(?:ư|u)ơng\s+\d+\.?|\d+(?:\.\d+)*))\s*[-–:]?\s*(?P<title>.+?)\s*$"
    )

    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        m = tail_re.match(s)
        if not m:
            continue
        body = m.group("body").strip()
        try:
            page_1b = int(m.group("page").strip())
        except ValueError:
            continue
        page0 = max(0, page_1b - 1)

        m2 = num_re.match(body)
        if m2:
            numbering = m2.group("num").strip()
            title = m2.group("title").strip()
        else:
            numbering = None
            title = body.strip()
        title = strip_leading_punct(re.sub(r"\s+", " ", title))

        anchors.append(
            Anchor(numbering=numbering, title=title, page_hint=page0, raw=raw)
        )

    return anchors


# =============================
# PDF → candidates
# =============================
@dataclass
class Candidate:
    page: int  # 0-based
    text_raw: str
    numbering: Optional[str]
    font_size: float
    y_center: float
    bbox: Tuple[float, float, float, float]
    is_bold: bool
    is_toc_like: bool


def _detect_numbering_from_text(text: str) -> Tuple[Optional[str], str]:
    s = text.strip()
    m = re.match(
        r"^(?P<num>(?:CH(?:Ư|U)ƠNG\s+\d+|Ch(?:ư|u)ơng\s+\d+|\d+(?:\.\d+)*))\s*[-–:]?\s*(?P<rest>.*)$",
        s,
    )
    if m:
        num = m.group("num").strip()
        rest = m.group("rest").strip()
        return num, strip_leading_punct(rest)
    return None, strip_leading_punct(s)


def _span_bbox_union(spans) -> Tuple[float, float, float, float]:
    xs0, ys0, xs1, ys1 = [], [], [], []
    for sp in spans:
        bb = sp.get("bbox")
        if not bb:
            continue
        x0, y0, x1, y1 = map(float, bb)
        xs0.append(x0)
        ys0.append(y0)
        xs1.append(x1)
        ys1.append(y1)
    if not xs0:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs0), min(ys0), max(xs1), max(ys1))


def _spans_to_text_stats(
    spans,
) -> Tuple[str, float, float, Tuple[float, float, float, float], bool]:
    texts = [sp.get("text", "").strip() for sp in spans if sp.get("text")]
    text_raw = " ".join(t for t in texts if t)
    sizes = [float(sp.get("size", 0.0)) for sp in spans if sp.get("size")]
    y_centers = []
    bold_flags = []
    for sp in spans:
        bb = sp.get("bbox")
        if bb:
            y_centers.append((float(bb[1]) + float(bb[3])) / 2.0)
        fontname = (sp.get("font") or "").lower()
        bold_flags.append(any(k in fontname for k in ("bold", "black", "heavy")))
    font_size = float(sum(sizes) / len(sizes)) if sizes else 0.0
    y_center = float(sum(y_centers) / len(y_centers)) if y_centers else 0.0
    bbox = _span_bbox_union(spans)
    is_bold = any(bold_flags)
    return text_raw.strip(), font_size, y_center, bbox, is_bold


def page_candidates(doc, page_index: int) -> List[Candidate]:
    page = doc[page_index]
    data = page.get_text("dict")
    cands: List[Candidate] = []

    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            text_raw, fsize, ymid, bbox, is_bold = _spans_to_text_stats(spans)
            if not text_raw:
                continue
            numbering, _ = _detect_numbering_from_text(text_raw)
            toc_like = bool(re.search(r"\d{1,4}\s*$", text_raw)) and (
                ("..." in text_raw)
                or ("·" in text_raw)
                or ("•" in text_raw)
                or ("–" in text_raw)
                or ("—" in text_raw)
                or ("---" in text_raw)
            )
            cands.append(
                Candidate(
                    page=page_index,
                    text_raw=text_raw,
                    numbering=numbering,
                    font_size=fsize,
                    y_center=ymid,
                    bbox=bbox,
                    is_bold=is_bold,
                    is_toc_like=toc_like,
                )
            )

    return _merge_split_number_title(cands)


def _merge_split_number_title(cands: List[Candidate]) -> List[Candidate]:
    out: List[Candidate] = []
    i = 0
    only_num_re = re.compile(
        r"^\s*(?:CH(?:Ư|U)ƠNG\s+\d+|Ch(?:ư|u)ơng\s+\d+|\d+(?:\.\d+)*)\s*$"
    )
    while i < len(cands):
        cur = cands[i]
        if only_num_re.match(cur.text_raw) and (i + 1) < len(cands):
            nxt = cands[i + 1]
            if nxt.page == cur.page:
                same_row = abs(nxt.y_center - cur.y_center) <= max(
                    2.5, 0.12 * max(cur.font_size, 1)
                )
                if same_row:
                    merged_text = (
                        f"{cur.text_raw.strip()} {nxt.text_raw.strip()}".strip()
                    )
                    num, _ = _detect_numbering_from_text(merged_text)
                    merged_bbox = (
                        min(cur.bbox[0], nxt.bbox[0]),
                        min(cur.bbox[1], nxt.bbox[1]),
                        max(cur.bbox[2], nxt.bbox[2]),
                        max(cur.bbox[3], nxt.bbox[3]),
                    )
                    out.append(
                        replace(
                            nxt,
                            text_raw=merged_text,
                            numbering=num,
                            bbox=merged_bbox,
                            y_center=(cur.y_center + nxt.y_center) / 2.0,
                            is_bold=(cur.is_bold or nxt.is_bold),
                        )
                    )
                    i += 2
                    continue
        out.append(cur)
        i += 1
    return out


# =============================
# Matching
# =============================
@dataclass
class Scored:
    cand: Candidate
    score: float
    method: str  # "T", "T+N", "p+0_A_strict", "p+0_B_relaxed"


def _compile_num_fuzzy(numbering: Optional[str]) -> Optional[re.Pattern]:
    if not numbering:
        return None
    n = numbering
    n = re.sub(r"(?i)ch(?:ư|u)ơng", "ch(?:ư|u)ơng", n)
    pat = re.escape(n)
    pat = pat.replace(r"\.", r"[\.|\-–·•]\s*")
    try:
        return re.compile(r"\b" + pat + r"\b", re.IGNORECASE)
    except re.error:
        return None


def score_match(
    anchor: Anchor,
    cand: Candidate,
    page_hint: int,
    toc_penalty: float,
    prefer_num_radius: int,
    toc_mode: str,
    legacy_phase: Optional[str] = None,
) -> Scored:
    title_sim = sim(anchor.title, cand.text_raw)
    score = title_sim
    method = "T"

    num_re = _compile_num_fuzzy(anchor.numbering)
    numbering_ok = bool(num_re and num_re.search(cand.text_raw))
    if numbering_ok:
        score += 0.10
        method = "T+N"

    # legacy_phase mapping
    if legacy_phase == "A_strict":
        method = "p+0_A_strict"
    elif legacy_phase == "B_relaxed" and numbering_ok:
        method = "p+0_B_relaxed"

    # TOC handling
    dist = abs(cand.page - page_hint)
    if toc_mode in ("on", "penalize"):
        if cand.is_toc_like:
            if not (numbering_ok and dist <= prefer_num_radius):
                score -= toc_penalty

    # Distance penalty
    if dist > 0:
        score -= min(0.02 * dist, 0.20)

    return Scored(cand=cand, score=score, method=method)


def find_best_for_anchor(
    anchor: Anchor,
    cand_by_page: Dict[int, List[Candidate]],
    page_count: int,
    window: int,
    thr: float,
    strong_thr: float,
    debug: bool,
    toc_mode: str,
    toc_penalty: float,
    prefer_num_radius: int,
) -> Optional[Scored]:
    N = max(0, min(page_count - 1, anchor.page_hint))

    # Legacy pre-pass (±1), require numbering if anchor has numbering
    pages_legacy = [p for off in (-1, 0, 1) if 0 <= (p := N + off) < page_count]
    best_legacy: Optional[Scored] = None
    num_re = _compile_num_fuzzy(anchor.numbering)
    for p in pages_legacy:
        for c in cand_by_page.get(p, []):
            if anchor.numbering and (not num_re or not num_re.search(c.text_raw)):
                continue
            sc = score_match(
                anchor,
                c,
                page_hint=N,
                toc_penalty=toc_penalty,
                prefer_num_radius=prefer_num_radius,
                toc_mode=toc_mode,
                legacy_phase="A_strict",
            )
            if (best_legacy is None) or (sc.score > best_legacy.score):
                best_legacy = sc
    if best_legacy and best_legacy.score >= (thr - 0.03):
        if debug:
            d = best_legacy.cand.page - N
            print(
                f"[match-legacy] '{anchor.title[:60]}' hint={N+1} -> p{best_legacy.cand.page+1} Δ={d:+d} score={best_legacy.score:.3f} {best_legacy.method}"
            )
        return best_legacy

    # Window ±window
    pages = [
        p for off in range(-window, window + 1) if 0 <= (p := N + off) < page_count
    ]
    scored: List[Scored] = []
    for p in pages:
        for c in cand_by_page.get(p, []):
            phase = "B_relaxed" if (p in pages_legacy) else None
            scored.append(
                score_match(
                    anchor,
                    c,
                    page_hint=N,
                    toc_penalty=toc_penalty,
                    prefer_num_radius=prefer_num_radius,
                    toc_mode=toc_mode,
                    legacy_phase=phase,
                )
            )
    best = max(scored, key=lambda x: x.score) if scored else None

    # Whole-doc fallback
    if not best or best.score < thr:
        scored2: List[Scored] = []
        for p, lst in cand_by_page.items():
            for c in lst:
                scored2.append(
                    score_match(
                        anchor,
                        c,
                        page_hint=N,
                        toc_penalty=toc_penalty,
                        prefer_num_radius=prefer_num_radius,
                        toc_mode=toc_mode,
                    )
                )
        if scored2:
            b2 = max(scored2, key=lambda x: x.score)
            if (not best) or (b2.score > best.score):
                best = b2

    if not best:
        if debug:
            print(f"[nohit] '{anchor.title}' hint={N+1} (no candidates)")
        return None

    if best.score >= thr or best.score >= strong_thr:
        if debug:
            d = best.cand.page - N
            print(
                f"[match] '{anchor.title[:60]}' hint={N+1} -> p{best.cand.page+1} Δ={d:+d} score={best.score:.3f} {best.method}"
            )
        return best

    if debug:
        print(f"[nohit] '{anchor.title[:60]}' hint={N+1} best={best.score:.3f}")
    return None


# =============================
# Legacy geometry (shared rules)
# =============================
@dataclass
class LegacyRow:
    numbering: Optional[str]
    title: str
    page_start: int
    page_end: int
    y_boundary_start: float
    y_boundary_end: float
    x0: float
    y0: float
    x1: float
    y1: float
    match_score: float
    match_method: str
    matched_text: str


def compute_legacy_geometry(
    doc, matched: List[Tuple[Anchor, Scored]]
) -> List[LegacyRow]:
    # Sort by (page, y)
    items = []
    for a, s in matched:
        c = s.cand
        items.append((c.page, c.bbox[1], a, s))  # sort by top y
    items.sort(key=lambda t: (t[0], t[1]))

    rows: List[LegacyRow] = []
    for i, (_, _, a, s) in enumerate(items):
        c = s.cand
        page_start = c.page + 1
        # find next heading (any page)
        if i + 1 < len(items):
            next_page = items[i + 1][0]
            next_c = items[i + 1][3].cand
            if next_page == c.page:
                y_end = float(next_c.bbox[3])  # đáy heading kế tiếp cùng trang
                page_end = page_start
            else:
                page_rect = doc[c.page].rect
                y_end = float(page_rect.br.y)  # cuối trang hiện tại
                page_end = (
                    next_page + 1
                )  # tới ngay trước heading kế tiếp (trang kế tiếp)
        else:
            page_rect = doc[c.page].rect
            y_end = float(page_rect.br.y)
            page_end = page_start

        rows.append(
            LegacyRow(
                numbering=a.numbering,
                title=a.title,
                page_start=page_start,
                page_end=page_end,
                y_boundary_start=float(c.bbox[3]),  # đáy heading hiện tại
                y_boundary_end=float(y_end),
                x0=float(c.bbox[0]),
                y0=float(c.bbox[1]),
                x1=float(c.bbox[2]),
                y1=float(c.bbox[3]),
                match_score=float(s.score),
                match_method=s.method,
                matched_text=c.text_raw,
            )
        )
    return rows


# =============================
# Delta estimation & TOC pages
# =============================


def estimate_global_delta(
    anchors: List[Anchor],
    cand_by_page: Dict[int, List[Candidate]],
    page_count: int,
    window: int,
    toc_mode: str,
    toc_penalty: float,
    prefer_num_radius: int,
    debug: bool = False,
) -> int:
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
            toc_mode=toc_mode,
            toc_penalty=toc_penalty,
            prefer_num_radius=prefer_num_radius,
        )
        if s:
            deltas.append(s.cand.page - a.page_hint)
    if deltas:
        d = int(round(stats.median(deltas)))
        if debug:
            print(f"[delta] estimated global page delta = {d}")
        return d
    if anchors and min(a.page_hint for a in anchors) >= page_count:
        d = -min(a.page_hint for a in anchors)
        if debug:
            print(f"[delta] rebase to 0 = {d}")
        return d
    return 0


# =============================
# Main
# =============================


def run(
    pdf_path: Path,
    toc_path: Path,
    out_path: Path,
    window: int,
    thr: float,
    strong_thr: float,
    debug: bool,
    toc_mode: str,
    toc_penalty: float,
    toc_min_lines: int,
    prefer_num_radius: int,
    emit_compat_wrapper: bool,
    rounding: int,
) -> None:
    anchors = parse_toc_lines(toc_path)
    if debug:
        print(f"Parsed {len(anchors)} TOC anchors")
        for a in anchors[:10]:
            print(
                f"  - num={a.numbering!r}, title={a.title!r}, page_hint={a.page_hint+1}"
            )

    doc = fitz.open(str(pdf_path))
    page_count = doc.page_count
    cand_by_page: Dict[int, List[Candidate]] = {
        p: page_candidates(doc, p) for p in range(page_count)
    }

    # detect TOC pages
    toc_pages = set()
    for p, lst in cand_by_page.items():
        toc_like_lines = sum(1 for c in lst if c.is_toc_like)
        if toc_like_lines >= toc_min_lines:
            toc_pages.add(p)
        if any(
            "MỤC LỤC" in c.text_raw.upper() or "TABLE OF CONTENTS" in c.text_raw.upper()
            for c in lst
        ):
            toc_pages.add(p)

    # delta
    delta = estimate_global_delta(
        anchors,
        cand_by_page,
        page_count,
        window=10,
        toc_mode=toc_mode,
        toc_penalty=toc_penalty,
        prefer_num_radius=prefer_num_radius,
        debug=debug,
    )
    if delta:
        for a in anchors:
            a.page_hint = min(max(0, a.page_hint + delta), page_count - 1)

    matched_pairs: List[Tuple[Anchor, Scored]] = []
    unmatched_list = []
    for a in anchors:
        s = find_best_for_anchor(
            a,
            cand_by_page,
            page_count,
            window=window,
            thr=thr,
            strong_thr=strong_thr,
            debug=debug,
            toc_mode=toc_mode,
            toc_penalty=toc_penalty,
            prefer_num_radius=prefer_num_radius,
        )
        if s:
            matched_pairs.append((a, s))
        else:
            unmatched_list.append(
                {
                    "numbering": a.numbering,
                    "title": a.title,
                    "page_hint": a.page_hint + 1,
                }
            )

    legacy_rows = compute_legacy_geometry(doc, matched_pairs)

    # rounding option
    def maybe_round(v: float):
        if isinstance(v, float) and rounding >= 0:
            return round(v, rounding)
        return v

    if not emit_compat_wrapper:
        # PURE LEGACY LIST (giống file gốc – thứ tự, tên trường)
        out_list = []
        for row in legacy_rows:
            out_list.append(
                {
                    "numbering": row.numbering,
                    "title": row.title,
                    "page_start": row.page_start,
                    "page_end": row.page_end,
                    "y_boundary_start": maybe_round(row.y_boundary_start),
                    "y_boundary_end": maybe_round(row.y_boundary_end),
                    "x0": maybe_round(row.x0),
                    "y0": maybe_round(row.y0),
                    "x1": maybe_round(row.x1),
                    "y1": maybe_round(row.y1),
                    "match_score": maybe_round(row.match_score),
                    "match_method": row.match_method,
                    "matched_text": row.matched_text,
                }
            )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(out_list, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if debug:
            print(
                f"[done] matched={len(out_list)} unmatched={len(unmatched_list)} → {out_path}"
            )
        return

    # COMPAT WRAPPER + legacy inlined
    matched_out = []
    for a, s in matched_pairs:
        c = s.cand
        # map theo (page, title) – đủ ổn vì title đã chuẩn hoá từ TOC
        lr = next(
            (
                r
                for r in legacy_rows
                if r.page_start == c.page + 1 and r.title == a.title
            ),
            None,
        )
        legacy_blob = None
        if lr:
            legacy_blob = {
                "numbering": lr.numbering,
                "title": lr.title,
                "page_start": lr.page_start,
                "page_end": lr.page_end,
                "y_boundary_start": maybe_round(lr.y_boundary_start),
                "y_boundary_end": maybe_round(lr.y_boundary_end),
                "x0": maybe_round(lr.x0),
                "y0": maybe_round(lr.y0),
                "x1": maybe_round(lr.x1),
                "y1": maybe_round(lr.y1),
                "match_score": maybe_round(lr.match_score),
                "match_method": lr.match_method,
                "matched_text": lr.matched_text,
            }
        matched_out.append(
            {
                "numbering": a.numbering,
                "title": a.title,
                "page": c.page + 1,
                "matched_text": c.text_raw,
                "score": maybe_round(float(s.score)),
                "method": s.method,
                "legacy": legacy_blob,
            }
        )

    out = {
        "pdf": str(pdf_path),
        "toc": str(toc_path),
        "page_count": page_count,
        "matched": matched_out,
        "unmatched": unmatched_list,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    if debug:
        print(
            f"[done] matched={len(matched_out)} unmatched={len(unmatched_list)} → {out_path}"
        )


def main():
    ap = argparse.ArgumentParser(
        description="TOC→Heading matcher (harmonized legacy geometry)"
    )
    ap.add_argument("--pdf", required=True, type=Path)
    ap.add_argument("--toc", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--window", type=int, default=3)
    ap.add_argument("--thr", type=float, default=0.82)
    ap.add_argument("--strong-thr", type=float, default=0.93)
    ap.add_argument("--toc-mode", choices=["on", "penalize", "off"], default="penalize")
    ap.add_argument("--toc-penalty", type=float, default=0.15)
    ap.add_argument("--toc-min-lines", type=int, default=8)
    ap.add_argument("--prefer-numbering-radius", type=int, default=1)
    ap.add_argument("--emit-compat-wrapper", action="store_true")
    ap.add_argument(
        "--round",
        type=int,
        default=-1,
        help="-1 = không làm tròn; >=0 = số chữ số thập phân",
    )
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    run(
        args.pdf,
        args.toc,
        args.out,
        args.window,
        args.thr,
        args.strong_thr,
        args.debug,
        toc_mode=args.toc_mode,
        toc_penalty=args.toc_penalty,
        toc_min_lines=args.toc_min_lines,
        prefer_num_radius=args.prefer_numbering_radius,
        emit_compat_wrapper=args.emit_compat_wrapper,
        rounding=args.round,
    )


if __name__ == "__main__":
    main()
