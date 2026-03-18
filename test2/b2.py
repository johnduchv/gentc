import sys
import json
from heading_finder_merged import HeadingSectionFinder

pdf_path = sys.argv[1]      # đường dẫn PDF
toc_path = sys.argv[2]      # đường dẫn toc.txt hoặc toc.json
out_path = sys.argv[3] if len(sys.argv) > 3 else "output_headings.json"

finder = HeadingSectionFinder(debug=True)
headings = finder.extract_from_path(pdf_path, toc_path)
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(headings, f, ensure_ascii=False, indent=2)
print(f"Saved {len(headings)} headings to {out_path}")