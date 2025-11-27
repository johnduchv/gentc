
import re
import sys
from pathlib import Path

def patch_file(target_path: str) -> None:
    p = Path(target_path)
    if not p.exists():
        print(f"[ERR] File not found: {p}")
        sys.exit(1)
    src = p.read_text(encoding="utf-8")

    # 1) Inject BOUNDARY_PAD_PT if missing
    if "BOUNDARY_PAD_PT" not in src:
        src = src.replace(
            "# --------------------- Section boundary",
            "# --------------------- Section boundary\nBOUNDARY_PAD_PT = 1.0  # padding (pt) for top-boundary inclusion\n"
        )

    # 2) Include heading line at start: y_top - pad
    src = re.sub(
        r"y_boundary_start\s*=\s*c\.y_bottom",
        "y_boundary_start = max(0.0, c.bbox[1] - BOUNDARY_PAD_PT)",
        src
    )
    # If there is a finalize that sets cur.y_boundary_start = ...
    src = re.sub(
        r"cur\.y_boundary_start\s*=\s*[^ \n#]+",
        "cur.y_boundary_start = max(0.0, float(cur.bbox[1]) - float(BOUNDARY_PAD_PT))",
        src
    )

    # 3) End boundary: next y_top - pad (keep 'last to page bottom' logic intact)
    src = re.sub(
        r"cur\.y_boundary_end\s*=\s*([a-zA-Z_][a-zA-Z0-9_]*\.y_top|next_y_top)",
        r"cur.y_boundary_end = max(0.0, \1 - float(BOUNDARY_PAD_PT))",
        src
    )

    # 4) Add CLI flag --boundary-pad if the argparse block exists but flag not added yet
    if "--boundary-pad" not in src and "args = ap.parse_args()" in src:
        src = src.replace(
            'args = ap.parse_args()\n\n    # Override join config defaults',
            '''ap.add_argument("--boundary-pad", type=float, default=BOUNDARY_PAD_PT,
                        help="Padding (pt) subtracted from y_top for start/end boundaries (include heading line).")
    args = ap.parse_args()

    # Override boundary pad from CLI
    global BOUNDARY_PAD_PT
    BOUNDARY_PAD_PT = args.boundary_pad

    # Override join config defaults'''
        )

    # 5) Save .bak and write back
    bak = p.with_suffix(p.suffix + ".bak")
    bak.write_text(src, encoding="utf-8")  # write patched content to .bak for safety
    # Now copy bak over original
    p.write_text(src, encoding="utf-8")

    print(f"[OK] Patched {p} (backup also written: {bak.name})")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python patch_heading_v3_topbounder.py <path_to_heading_joined_v3.py>")
        sys.exit(1)
    patch_file(sys.argv[1])
