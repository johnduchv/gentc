from __future__ import annotations

import re, json, unicodedata, argparse, statistics as stats
import difflib
from dataclasses import dataclass, asdict
from typing import List, Tuple, Dict, Optional
import fitz  # PyMuPDF

# --------------------- Utilities ---------------------
def strip_accents(s: str) -> str:
    if not s:
        return s
    nfkd = unicodedata.normalize("NFKD", s)
    return ''.join(ch for ch in nfkd if not unicodedata.combining(ch))

def normalize_whitespace_keep_one(s: str) -> str:
    return re.sub(r'\s+', ' ', s or '').strip()

def squash_no_space(s: str) -> str:
    return (s or '').replace(' ', '')

def to_token_and_variants(text: str):
    t = normalize_whitespace_keep_one(text).lower()
    s1 = squash_no_space(t)
    s2 = squash_no_space(strip_accents(t))
    return t, s1, s2

def fuzzy_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()

def fuzzy_ratio_raw(a: str, b: str) -> float:
    return fuzzy_ratio(a, b)

_bold_name_re = re.compile(r'bold|black|heavy|medium|demi', re.I)

ROMAN_MAP = {
    'm':1000,'cm':900,'d':500,'cd':400,'c':100,'xc':90,
    'l':50,'xl':40,'x':10,'ix':9,'v':5,'iv':4,'i':1
}
def roman_to_int(s: str) -> Optional[int]:
    s = (s or '').lower()
    i, num = 0, 0
    while i < len(s):
        if i+1 < len(s) and s[i:i+2] in ROMAN_MAP:
            num += ROMAN_MAP[s[i:i+2]]; i += 2
        elif s[i] in ROMAN_MAP:
            num += ROMAN_MAP[s[i]]; i += 1
        else:
            return None
    return num if num > 0 else None

def canonical_numbering_from_text(txt: str):
    """Extract numbering like 3 or 3.2.1 or Chương 3. Return (numbering, title_core)."""
    s = normalize_whitespace_keep_one(txt)
    m = re.match(r'(?i)ch[uư]ơng\s+([0-9ivxlcdm]+)[\s:\-\.]*(.*)$', s)
    if m:
        g = m.group(1)
        rest = m.group(2).strip()
        if g.isdigit():
            return g, rest or s
        val = roman_to_int(g)
        if val is not None:
            return str(val), rest or s
    m = re.match(r'^\s*((?:\d+\.)*\d+)\.?\s+(.*)$', s)
    if m:
        return m.group(1), m.group(2).strip() or s
    return None, s

# --------------------- Data classes ---------------------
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
    bbox: Tuple[float, float, float, float]
    y_top: float
    y_bottom: float
    font_size: float
    is_bold: bool

@dataclass
class Scored:
    cand: 'Candidate'
    score: float
    method: str

@dataclass
class MatchResult:
    level: int
    numbering: Optional[str]
    title: str
    title_raw: str
    page_start: int
    bbox: Tuple[float, float, float, float]
    y_boundary_start: float
    page_end: int
    y_boundary_end: float
    toc_ref: Dict[str, object]
    match_score: float
    match_method: str
    style_features: Dict[str, object]
    section_id: str

# --------------------- TOC parsing ---------------------
def parse_toc_file(path: str) -> List['Anchor']:
    lines = []
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            page = None
            m = re.search(r'(\d+)\s*$', line)
            if m:
                page = int(m.group(1))
                core = line[:m.start()].rstrip('. ').strip()
            else:
                core = line
                page = 1
            core = re.sub(r'\.\s*\.\s*\.+$', '', core).strip()
            num, title_core = canonical_numbering_from_text(core)
            raw_compact = squash_no_space(core)
            if not title_core:
                title_core = raw_compact
            level = None
            if num:
                level = len(num.split('.'))
            lines.append(Anchor(raw=core, numbering=num, title_core=squash_no_space(title_core), page_hint=max(0, page-1), level=level))
    return lines

# --------------------- Candidate extraction ---------------------
def _page_lines(page: fitz.Page):
    d = page.get_text('dict')
    spans_all = []
    lines = []
    for b in d.get('blocks', []):
        for l in b.get('lines', []):
            spans = l.get('spans', [])
            if not spans:
                continue
            text = ''.join(s.get('text', '') for s in spans).strip()
            if not text:
                continue
            xs, ys = [], []
            any_bold, max_size = False, 0.0
            for s in spans:
                max_size = max(max_size, s.get('size', 0.0))
                any_bold = any_bold or bool(_bold_name_re.search(s.get('font', '')))
                bb = s.get('bbox')
                if bb:
                    l_, t_, r_, b_ = bb
                    xs += [l_, r_]; ys += [t_, b_]
                spans_all.append(s)
            if not xs or not ys:
                continue
            lft, top, rgt, btm = min(xs), min(ys), max(xs), max(ys)
            lines.append((text, (lft, top, rgt, btm), max_size, any_bold))
    if spans_all:
        sizes = [s.get('size', 0.0) for s in spans_all]
        med = stats.median(sizes) if sizes else 10.0
        p80 = stats.quantiles(sizes, n=5)[-1] if len(sizes) >= 5 else med
    else:
        med, p80 = 10.0, 12.0
    return lines, med, p80

def _looks_headingish(txt: str) -> bool:
    s = txt.lower().strip()
    if re.match(r'^ch[uư]ơng\s+\w+', s): return True
    if re.match(r'^\d+(\.\d+)*\s', s): return True
    if re.match(r'^[ivxlcdm]+\s', s): return True
    return False

def page_candidates(doc: fitz.Document, page: fitz.Page) -> List['Candidate']:
    page_num = page.number
    lines, med, p80 = _page_lines(page)
    out = []
    for text, bbox, size, bold in lines:
        token, squash, nodiac = to_token_and_variants(text)
        num, title_core = canonical_numbering_from_text(text)
        out.append(Candidate(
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
            is_bold=bold
        ))
    return out

def build_candidates(doc: fitz.Document) -> Dict[int, List['Candidate']]:
    out = {}
    for i in range(len(doc)):
        out[i] = page_candidates(doc, doc[i])
    return out

# --------------------- Joined-line fallback (v3) ---------------------
class _JOIN_CONF:
    MAX_GAP_PT: float = 48.0
    GAP_K_BY_SIZE: float = 0.4
    X_TOL_PT: float = 12.0
    SIZE_DELTA_PT: float = 1.0
    MAX_MERGED_LEN: int = 140
    OVERLAP_X_RATIO: float = 0.60
    TRY_THREE_LINES: bool = True
    PENALTY: float = 0.005

from dataclasses import dataclass as _dataclass

@_dataclass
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

def _page_lines_struct(page: fitz.Page):
    d = page.get_text('dict')
    spans_all = []
    lines = []
    for b in d.get('blocks', []):
        for l in b.get('lines', []):
            spans = l.get('spans', [])
            if not spans:
                continue
            raw = ''.join(s.get('text', '') for s in spans).strip()
            if not raw:
                continue
            xs, ys = [], []
            any_bold, max_size = False, 0.0
            for s in spans:
                max_size = max(max_size, s.get('size', 0.0))
                any_bold = any_bold or bool(_bold_name_re.search(s.get('font', '')))
                bb = s.get('bbox')
                if bb:
                    xs += [bb[0], bb[2]]
                    ys += [bb[1], bb[3]]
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
        sizes = [s.get('size', 0.0) for s in spans_all]
        med = stats.median(sizes) if sizes else 10.0
        p80 = stats.quantiles(sizes, n=5)[-1] if len(sizes) >= 5 else med
    else:
        med, p80 = 10.0, 12.0
    return lines, med, p80

def _can_join_pair(a: _LineRec, b: _LineRec, med: float, p80: float, conf: _JOIN_CONF) -> bool:
    max_font = max(a.font_size, b.font_size)
    max_gap = max(conf.MAX_GAP_PT, conf.GAP_K_BY_SIZE * max_font + 1.5)
    gap = b.y_top - a.y_bottom
    if gap < -1 or gap > max_gap:
        return False
    ax, bx = a.bbox[0], b.bbox[0]
    ac = (a.bbox[0]+a.bbox[2])/2.0; bc = (b.bbox[0]+b.bbox[2])/2.0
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
    merged_len = len(normalize_whitespace_keep_one(a.text) + ' ' + normalize_whitespace_keep_one(b.text))
    if merged_len > conf.MAX_MERGED_LEN:
        return False
    return True

def _merge_text(*txts: str) -> str:
    return normalize_whitespace_keep_one(' '.join(t.strip() for t in txts if t and t.strip()))

def _mk_cand_from_lines(page: fitz.Page, lines: List[_LineRec]) -> Optional['Candidate']:
    if not lines:
        return None
    merged_text = _merge_text(*[ln.text for ln in lines])
    if not merged_text:
        return None
    token, squash, nodiac = to_token_and_variants(merged_text)
    num, title_core = canonical_numbering_from_text(merged_text)
    has_numbering = num is not None
    style_prominent = any(ln.is_bold for ln in lines) or max(ln.font_size for ln in lines) >= 12.0
    if not (has_numbering or _looks_headingish(merged_text) or style_prominent):
        return None
    lft = min(ln.bbox[0] for ln in lines); top = min(ln.bbox[1] for ln in lines)
    rgt = max(ln.bbox[2] for ln in lines); btm = max(ln.bbox[3] for ln in lines)
    return Candidate(
        page=page.number,
        text_raw=merged_text,
        text_token=token,
        text_squash=squash,
        text_nodiac_squash=nodiac,
        numbering=num,
        title_core=title_core,
        bbox=(lft, top, rgt, btm),
        y_top=top, y_bottom=btm,
        font_size=max(ln.font_size for ln in lines),
        is_bold=any(ln.is_bold for ln in lines),
    )

def page_joined_candidates(page: fitz.Page, conf: _JOIN_CONF) -> List['Candidate']:
    """vertical pair/triplet + horizontal baseline join"""
    lines, med, p80 = _page_lines_struct(page)
    out = []
    # vertical pair
    for i in range(len(lines)-1):
        a, b = lines[i], lines[i+1]
        if _can_join_pair(a, b, med, p80, conf):
            c = _mk_cand_from_lines(page, [a, b])
            if c: out.append(c)
    # vertical triplet
    if conf.TRY_THREE_LINES and len(lines) >= 3:
        for i in range(len(lines)-2):
            a, b, c = lines[i], lines[i+1], lines[i+2]
            if _can_join_pair(a, b, med, p80, conf) and _can_join_pair(b, c, med, p80, conf):
                cd = _mk_cand_from_lines(page, [a, b, c])
                if cd: out.append(cd)
    # horizontal baseline: numbering + title on same baseline
    def _looks_number_only(t: str) -> bool:
        low = t.strip().lower()
        if re.fullmatch(r'\d+(\.\d+){0,3}', low): return True
        if re.fullmatch(r'ch[uư]ơng\s+\d+', low): return True
        return False
    for i in range(len(lines)-1):
        a, b = lines[i], lines[i+1]
        if abs(a.y_top - b.y_top) <= 2.0 and abs(a.y_bottom - b.y_bottom) <= 2.0:
            if _looks_number_only(a.text) and (len(b.text.strip()) >= 3):
                c = _mk_cand_from_lines(page, [a, b])
                if c: out.append(c)
            elif _looks_number_only(b.text) and (len(a.text.strip()) >= 3):
                c = _mk_cand_from_lines(page, [b, a])
                if c: out.append(c)
    return out

def build_joined_candidates(doc: fitz.Document, conf: _JOIN_CONF) -> Dict[int, List['Candidate']]:
    out = {}
    for i in range(len(doc)):
        out[i] = page_joined_candidates(doc[i], conf)
    return out

# --------------------- Matching logic ---------------------
def score_match(anchor: Anchor, cand: Candidate) -> 'Scored':
    score = 0.0
    method_tier = ''
    num_score = 0.0
    if anchor.numbering and cand.numbering:
        if cand.numbering == anchor.numbering:
            num_score = 0.6
        elif cand.numbering.startswith(anchor.numbering + '.'):
            num_score = 0.5
        else:
            if '.' not in anchor.numbering and '.' not in cand.numbering:
                if anchor.numbering == cand.numbering:
                    num_score = 0.6
            else:
                num_score = 0.0
    elif anchor.numbering and not cand.numbering:
        num_score = 0.0
    elif not anchor.numbering:
        num_score = 0.0

    a_tok, a_sq, a_ndsq = to_token_and_variants(anchor.title_core)
    rA = fuzzy_ratio(a_tok, cand.text_token)
    rB = fuzzy_ratio(a_sq, cand.text_squash)
    rC = fuzzy_ratio_raw(a_ndsq, cand.text_nodiac_squash)

    style_bonus = 0.0
    if cand.is_bold: style_bonus += 0.03
    if cand.font_size >= 14.0: style_bonus += 0.05
    if cand.font_size >= 17.0: style_bonus += 0.05

    if (anchor.numbering and num_score >= 0.6 and rA >= 0.88) or (not anchor.numbering and rA >= 0.93):
        method_tier = 'A_strict'
        score = num_score + 0.3 * rA + style_bonus
    elif (anchor.numbering and num_score >= 0.5 and rB >= 0.80) or (not anchor.numbering and rB >= 0.85):
        method_tier = 'B_relaxed'
        score = num_score + 0.3 * rB + style_bonus
    elif (anchor.numbering and num_score >= 0.5 and rC >= 0.75) or (not anchor.numbering and rC >= 0.80):
        method_tier = 'C_fallback'
        score = num_score + 0.3 * rC + style_bonus
    else:
        method_tier = 'Z_weak'
        score = num_score * 0.8 + 0.2 * max(rA, rB, rC) + style_bonus * 0.5

    return Scored(cand=cand, score=score, method=method_tier)

def find_best_for_anchor(anchor: Anchor,
                         cand_by_page: Dict[int, List['Candidate']],
                         page_count: int,
                         cand_by_page_joined: Optional[Dict[int, List['Candidate']]] = None,
                         join_penalty: float = _JOIN_CONF.PENALTY) -> Optional['Scored']:
    pages_to_search = []
    N = anchor.page_hint
    for off in (-3, -2, -1, 0, 1, 2, 3):
        p = N + off
        if 0 <= p < page_count:
            pages_to_search.append(p)

    scored = []
    for p in pages_to_search:
        for c in cand_by_page.get(p, []):
            scored.append(score_match(anchor, c))
    if scored:
        best = max(scored, key=lambda x: x.score)
        if best.score >= 0.65:
            method = f"p{best.cand.page - N:+d}_{best.method}"
            return Scored(cand=best.cand, score=best.score, method=method)

    if cand_by_page_joined:
        scored2 = []
        for p in pages_to_search:
            for c in cand_by_page_joined.get(p, []):
                s = score_match(anchor, c)
                s = Scored(cand=s.cand, score=s.score - join_penalty, method=s.method + '_joined')
                scored2.append(s)
        if scored2:
            best2 = max(scored2, key=lambda x: x.score)
            if best2.score >= 0.65:
                method = f"p{best2.cand.page - N:+d}_{best2.method}"
                return Scored(cand=best2.cand, score=best2.score, method=method)
    return None

# --------------------- Section boundary ---------------------
BOUNDARY_PAD_PT = 1.0

def set_boundary_pad(v: float):
    global BOUNDARY_PAD_PT
    BOUNDARY_PAD_PT = v


def infer_level(numbering: Optional[str]) -> int:
    if numbering:
        return len(numbering.split('.'))
    return 1

def finalize_sections_topbound(matches: List['MatchResult'], doc: fitz.Document, pad: Optional[float] = None) -> None:
    if pad is None:
        pad = BOUNDARY_PAD_PT
    if not matches:
        return

    def _key(m: MatchResult):
        return (m.page_start, float(m.bbox[1]))
    matches.sort(key=_key)

    last_page_idx = len(doc) - 1
    last_page_h = float(doc[last_page_idx].rect.height)

    for i, cur in enumerate(matches):
        cur.y_boundary_start = max(0.0, float(cur.bbox[1]) - float(pad))
        if i + 1 < len(matches):
            nxt = matches[i + 1]
            cur.page_end = nxt.page_start
            next_top = float(nxt.bbox[1])
            cur.y_boundary_end = max(0.0, next_top - float(pad))
        else:
            cur.page_end = last_page_idx
            cur.y_boundary_end = last_page_h

        if (cur.page_end < cur.page_start) or (
            cur.page_end == cur.page_start and cur.y_boundary_end <= cur.y_boundary_start
        ):
            cur.page_end = cur.page_start
            cur.y_boundary_end = max(cur.y_boundary_start + 0.5, cur.y_boundary_start)

# --------------------- Main runner ---------------------
def run_with_debug(pdf_path: str, toc_path: str, debug: bool = False) -> List['Dict']:
    anchors = parse_toc_file(toc_path)
    if not anchors:
        raise RuntimeError('No TOC anchors parsed. Check your TOC file format.')
    if debug:
        print(f'Parsed {len(anchors)} TOC anchors:')
        for a in anchors:
            print(f'  - Numbering: {a.numbering}, Title: {a.title_core}, Page: {a.page_hint + 1}')

    doc = fitz.open(pdf_path)
    cand_by_page = build_candidates(doc)
    join_conf = _JOIN_CONF()
    cand_by_page_joined = build_joined_candidates(doc, join_conf)

    if debug:
        total_candidates = sum(len(cs) for cs in cand_by_page.values())
        tot_joined = sum(len(cs) for cs in cand_by_page_joined.values())
        print(f"\nFound {total_candidates} std candidates, {tot_joined} joined across {len(doc)} pages")

    matches: List['MatchResult'] = []
    unmatched: List['Anchor'] = []
    for a in anchors:
        best = find_best_for_anchor(a, cand_by_page, len(doc), cand_by_page_joined=cand_by_page_joined, join_penalty=_JOIN_CONF.PENALTY)
        if not best:
            unmatched.append(a)
            if debug:
                print(f"  Unmatched: {a.raw} ... {a.page_hint+1}")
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
            y_boundary_start=max(0.0, c.y_top - BOUNDARY_PAD_PT),
            page_end=c.page,
            y_boundary_end=c.y_bottom,
            toc_ref={'page_hint': a.page_hint, 'toc_text': f"{a.numbering or ''} {a.title_core}".strip()},
            match_score=round(best.score, 4),
            match_method=best.method,
            style_features={'font_size': round(c.font_size, 2), 'is_bold': bool(c.is_bold)},
            section_id=f"sec-{(a.numbering or 'x').replace('.', '-')}-{c.page}"
        )
        matches.append(mr)

        if debug:
            print(f"✓ Matched: {a.raw} ... {a.page_hint+1} -> Page {c.page+1}, Score: {best.score:.3f}")

    finalize_sections_topbound(matches, doc, pad=BOUNDARY_PAD_PT)

    if debug and unmatched:
        print(f"\n  Warning: {len(unmatched)} TOC entries were not matched:")
        for u in unmatched[:10]:
            print(f"   - {u.raw} ... {u.page_hint+1}")

    return [asdict(m) for m in matches]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pdf', required=True, help='Path to input PDF')
    ap.add_argument('--toc', required=True, help='Path to TOC text file')
    ap.add_argument('--out', required=False, default=None, help='Output JSON path (default: print to stdout)')
    ap.add_argument('--debug', action='store_true', help='Enable debug logging')

    ap.add_argument('--join-max-gap', type=float, default=_JOIN_CONF.MAX_GAP_PT, help='Max vertical gap (pt) to join.')
    ap.add_argument('--join-x-tol', type=float, default=_JOIN_CONF.X_TOL_PT, help='X alignment tolerance (pt).')
    ap.add_argument('--join-size-delta', type=float, default=_JOIN_CONF.SIZE_DELTA_PT, help='Allowed font size delta (pt).')
    ap.add_argument('--join-triplet', action='store_true', default=_JOIN_CONF.TRY_THREE_LINES, help='Allow joining 3 lines.')
    ap.add_argument('--boundary-pad', type=float, default=BOUNDARY_PAD_PT, help='Padding (pt) subtracted from y_top for start/end.')

    args = ap.parse_args()

    _JOIN_CONF.MAX_GAP_PT = args.join_max_gap
    _JOIN_CONF.X_TOL_PT = args.join_x_tol
    _JOIN_CONF.SIZE_DELTA_PT = args.join_size_delta
    _JOIN_CONF.TRY_THREE_LINES = args.join_triplet
    set_boundary_pad(args.boundary_pad)

    results = run_with_debug(args.pdf, args.toc, debug=args.debug)
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f'Wrote {len(results)} headings -> {args.out}')
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2))

if __name__ == '__main__':
    main()
