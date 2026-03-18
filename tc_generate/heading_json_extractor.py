#!/usr/bin/env python3
"""
Class-based refactor of the TOC→PDF heading matcher & section boundary finder.
- Preserves the original logic and fixes (numbering extraction, flexible matching).
- Adds clean entry points to accept either PDF path or PDF bytes.
- Supports TOC as a .txt file (one line per entry) or a JSON list (strings or dicts).
- Returns Python objects (list[dict]) and can also run as a CLI for quick tests.

Original script reference: a function-oriented module that matched TOC to headings
and produced section boundaries using PyMuPDF (fitz).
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

except Exception:  # pragma: no cover
    import difflib

    def fuzzy_ratio(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio()

    fuzzy_ratio_raw = fuzzy_ratio

import fitz  # PyMuPDF

# --------------------- Data models ---------------------

NBSP = "\u00a0"
INVISIBLES = ["\u200b", "\u200c", "\u200d", "\ufeff"]
DOTLIKE = r"[\.·•∙‧・⸱·]"

_ws_re = re.compile(r"\s+")
_hyphen_linebreak_re = re.compile(r"-\s*\n")
_num_sep_re = re.compile(r"\s*(?:" + DOTLIKE + r"|\-|\s)\s*")

# Robust numbering extraction patterns
_num_prefix_re = re.compile(
    r"^\s*(?:ch[uư]ơng|m[uư]c|section|§)?\s*(\d+(?:\s*(?:"
    + DOTLIKE
    + r"|\-|\s)\s*\d+)*)\s*\.?\s*",
    re.IGNORECASE,
)
_chapter_only_re = re.compile(
    r"^\s*(ch[uư]ơng|chapter)\s+(\d+)\s*\.?\s*", re.IGNORECASE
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


# --------------------- Normalization helpers ---------------------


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
    """Extract canonical numbering (e.g., "3.4.1") and title core from a heading line."""
    s0 = normalize_unicode(s)
    s1 = normalize_dots(s0)
    s1 = normalize_whitespace_keep_one(s1)

    m_ch = _chapter_only_re.search(s1)
    if m_ch:
        num = m_ch.group(2)
        title_core = s1[m_ch.end() :].strip()
        if title_core.startswith("."):
            title_core = title_core[1:].strip()
        return num, title_core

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


# --------------------- Class ---------------------


class HeadingSectionFinder:
    """
    Main class to:
      1) parse TOC anchors (from .txt lines or JSON list),
      2) extract heading candidates from PDF pages, and
      3) match + compute section boundaries.

    Typical usage:
        finder = HeadingSectionFinder(debug=True)
        results = finder.extract_from_path(pdf_path, toc_txt_path)
        # or with bytes / JSON TOC:
        results = finder.extract_from_binary(pdf_bytes, toc_items_json)

    Returns: list[dict] with page indices 1-based in the final dicts.
    """

    _bold_name_re = re.compile(r"bold", re.IGNORECASE)
    _page_at_end_re = re.compile(r"^(.*?)(\.{2,}|\s+)?(\d+)\s*$")

    def __init__(self, debug: bool = False):
        self.debug = debug

    # ---------- Public entry points ----------

    def extract_from_path(
        self,
        pdf_path: str,
        toc: Union[str, List[Union[str, Dict[str, Any]]]],
    ) -> List[Dict[str, Any]]:
        """
        Extract using a PDF path and TOC provided either as:
          - path to a .txt file (one TOC line per entry), or
          - already-loaded JSON list (strings or dicts).
        """
        if isinstance(toc, str):
            # assume it's a path to .txt or .json
            if toc.lower().endswith((".json", ".jsonl")):
                with open(toc, "r", encoding="utf-8") as f:
                    toc_items = json.load(f)
            else:
                toc_items = self._parse_toc_file(toc)
        else:
            toc_items = toc

        with fitz.open(pdf_path) as doc:
            return self._run_core(doc, toc_items)

    def extract_from_binary(
        self,
        pdf_bytes: bytes,
        toc_items: List[Union[str, Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Extract using PDF bytes (e.g., uploaded file) and a JSON TOC list."""
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            return self._run_core(doc, toc_items)

    def extract_from_path_with_list(
        self,
        pdf_path: str,
        toc_items: List[Dict[str, Any]],
        ) -> List[Dict[str, Any]]:
        """New: Extract directly with a PDF path and a Python list[dict] TOC."""
        with fitz.open(pdf_path) as doc:
            return self._run_core(doc, toc_items)
    
    def extract_from_stream(
        self,
        pdf_stream,
        toc_items: List[Union[str, Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Extract using a binary stream-like object (.read()) and a JSON TOC list."""
        data = pdf_stream.read()
        return self.extract_from_binary(data, toc_items)

    # ---------- Core pipeline ----------

    def _run_core(
        self,
        doc: fitz.Document,
        toc_items: List[Union[str, Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        anchors = self._anchors_from_items(toc_items)
        if not anchors:
            raise RuntimeError("No TOC anchors parsed. Check your TOC input.")

        if self.debug:
            print(f"Parsed {len(anchors)} TOC anchors:")
            for a in anchors:
                print(
                    f"  - Numbering: {a.numbering}, Title: {a.title_core}, Page: {a.page_hint + 1}"
                )

        cand_by_page = self._build_candidates(doc)
        if self.debug:
            total_candidates = sum(len(cs) for cs in cand_by_page.values())
            print(
                f"\nFound {total_candidates} heading candidates across {len(doc)} pages"
            )

        matches: List[MatchResult] = []
        unmatched: List[Anchor] = []

        for idx, a in enumerate(anchors):
            best = self._find_best_for_anchor(a, cand_by_page, len(doc))
            if not best:
                unmatched.append(a)
                if self.debug:
                    print(f"  Unmatched: {a.raw}")
                continue

            c = best["cand"]
            lvl = a.level if a.level is not None else self._infer_level(a.numbering)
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
                match_score=float(round(best["score"], 4)),
                match_method=best["method"],
                style_features={
                    "font_size": float(round(c.font_size, 2)),
                    "is_bold": bool(c.is_bold),
                },
                section_id=f"sec-{(a.numbering or a.title_core)[:32].replace(' ', '_')}-{idx}",
            )
            matches.append(mr)

            if self.debug:
                print(
                    f"✓ Matched: {a.raw} -> Page {c.page + 1}, Score: {best['score']:.3f}"
                )

        self._compute_sections(matches, doc)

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

    # ---------- TOC parsing ----------

    def _parse_toc_file(self, path: str) -> List[str]:
        with open(path, "r", encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip()]

    def _anchor_from_line(self, line: str) -> Optional[Anchor]:
        line = line.strip()
        m = self._page_at_end_re.match(line)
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

    def _anchor_from_dict(self, obj: Dict[str, Any]) -> Optional[Anchor]:
        """Allow dict items like {"raw": "1. Intro ... 3"} or fully specified fields."""
        if "raw" in obj and isinstance(obj["raw"], str):
            return self._anchor_from_line(obj["raw"])  # delegate to line parser

        title = str(obj.get("title_core") or obj.get("title") or "").strip()
        numbering = obj.get("numbering")
        page_hint_1b = int(obj.get("page_hint", obj.get("page", 1)))
        if not title and obj.get("text"):
            # try to parse a whole-line TOC text in the "text" field
            return self._anchor_from_line(str(obj["text"]))

        if not title:
            return None

        if numbering is None:
            # try to infer from title text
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
        self, items: Iterable[Union[str, Dict[str, Any]]]
    ) -> List[Anchor]:
        anchors: List[Anchor] = []
        for it in items:
            if isinstance(it, str):
                a = self._anchor_from_line(it)
            elif isinstance(it, dict):
                a = self._anchor_from_dict(it)
            else:
                a = None
            if a:
                anchors.append(a)
        return anchors

    # ---------- PDF candidate extraction ----------

    def _page_candidates(self, page: fitz.Page) -> List[Candidate]:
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
                any_bold = any(
                    self._bold_name_re.search(s.get("font", "")) for s in spans
                )

                xs, ys = [], []
                for s in spans:
                    bb = s.get("bbox")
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
                    )
                )
        return cand

    def _build_candidates(self, doc: fitz.Document) -> Dict[int, List[Candidate]]:
        return {i: self._page_candidates(doc[i]) for i in range(len(doc))}

    # ---------- Matching ----------

    def _score_match(self, anchor: Anchor, cand: Candidate) -> Dict[str, Any]:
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
                if "." not in anchor.numbering and "." not in cand.numbering:
                    if anchor.numbering == cand.numbering:
                        num_score = 0.6
                else:
                    num_score = 0.0
        elif anchor.numbering and not cand.numbering:
            num_score = 0.0
        else:
            num_score = 0.0

        a_tok, a_sq, a_ndsq = to_token_and_variants(anchor.title_core)
        rA = fuzzy_ratio(a_tok, cand.text_token)
        rB = fuzzy_ratio(a_sq, cand.text_squash)
        rC = fuzzy_ratio_raw(a_ndsq, cand.text_nodiac_squash)

        style_bonus = 0.0
        if cand.is_bold:
            style_bonus += 0.03
        style_bonus += min(0.07, max(0.0, (cand.font_size - 10.0) * 0.01))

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

        return {"cand": cand, "score": score, "method": method_tier}

    def _find_best_for_anchor(
        self, anchor: Anchor, cand_by_page: Dict[int, List[Candidate]], page_count: int
    ) -> Optional[Dict[str, Any]]:
        pages_to_search: List[int] = []
        N = anchor.page_hint
        for off in (-1, 0, 1):
            p = N + off
            if 0 <= p < page_count:
                pages_to_search.append(p)

        scored: List[Dict[str, Any]] = []
        for p in pages_to_search:
            for c in cand_by_page.get(p, []):
                scored.append(self._score_match(anchor, c))

        if not scored:
            return None
        best = max(scored, key=lambda x: x["score"])
        if best["score"] >= 0.65:
            method = f"p{best['cand'].page - N:+d}_{best['method']}"
            best = {**best, "method": method}
            return best
        return None

    # ---------- Section boundary computation ----------

    @staticmethod
    def _infer_level(numbering: Optional[str]) -> int:
        return len(numbering.split(".")) if numbering else 1

    @staticmethod
    def _compute_sections(matches: List[MatchResult], doc: fitz.Document) -> None:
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


# --------------------- CLI ---------------------


def _load_items_from_json(path: str) -> List[Union[str, Dict[str, Any]]]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    # Accept a single object or a list
    if isinstance(data, dict):
        data = [data]
    # Normalize
    out: List[Union[str, Dict[str, Any]]] = []
    for it in data:
        if isinstance(it, (str, dict)):
            out.append(it)
        else:
            out.append(str(it))
    return out


def main():  # pragma: no cover
    import argparse

    ap = argparse.ArgumentParser(
        description="Match TOC → PDF headings, output sections (JSON)"
    )
    ap.add_argument("--pdf", required=True, help="Path to input PDF")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--toc", help="Path to TOC .txt (one line per entry)")
    group.add_argument("--items_json", help="Path to JSON list (strings or dicts)")
    ap.add_argument("--out", help="Path to output JSON (default: print)")
    ap.add_argument("--debug", action="store_true", help="Enable debug logs")
    args = ap.parse_args()

    finder = HeadingSectionFinder(debug=args.debug)

    if args.items_json:
        items = _load_items_from_json(args.items_json)
        results = finder.extract_from_path(args.pdf, items)
    else:
        results = finder.extract_from_path(args.pdf, args.toc)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"Wrote {len(results)} headings → {args.out}")
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":  # pragma: no cover
    main()
