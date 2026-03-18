#!/usr/bin/env python3
"""
Optimized PDF Table of Contents Extractor
========================================

Refactored so that:
- It keeps all parsing behaviour of the original 0fa73694-0d5a-4f7e-a76c-35d462cba8a3.py
- It exposes extract_from_path(...) and extract_from_binary(...) like 5847e1e4-da3d-450b-9fc2-4befabd863da.py

Usage in your project:
    extractor = OptimizedTOCExtractor(debug=False)
    toc_items = extractor.extract_from_path(str(pdf_path))
"""

import pdfplumber
import re
import json
import logging
from typing import List, Dict, Optional, Tuple
from pathlib import Path
import argparse
import sys
from dataclasses import dataclass


@dataclass
class TOCItem:
    """Represents a single TOC item."""
    title: str
    page: int
    level: int
    raw_line: str


class OptimizedTOCExtractor:
    """TOC extractor optimized for real-world Vietnamese documents."""

    def __init__(self, debug: bool = False):
        """Initialize the extractor."""
        self.debug = debug
        self.setup_logging()

        # TOC keywords for finding start
        self.toc_keywords = [
            r'MỤC\s*LỤC', r'CONTENTS?', r'TABLE\s+OF\s+CONTENTS?'
        ]

    def setup_logging(self):
        """Setup logging configuration."""
        level = logging.DEBUG if self.debug else logging.INFO
        logging.basicConfig(
            level=level,
            format='%(asctime)s - %(levelname)s - %(message)s',
            handlers=[logging.StreamHandler(sys.stdout)]
        )
        self.logger = logging.getLogger(__name__)

    # ------------------------------------------------------------------
    # New high-level APIs (giống file 5847e1e4-...)
    # ------------------------------------------------------------------
    def extract_from_path(self, pdf_path: str) -> List[Dict]:
        """
        Main API: mở file PDF từ đường dẫn rồi trích TOC.

        Tương thích với cách dùng:
            extractor = OptimizedTOCExtractor(debug=False)
            toc_items = extractor.extract_from_path(str(pdf_path))
        """
        try:
            self.logger.info(f"Starting optimized TOC extraction from: {pdf_path}")

            if not Path(pdf_path).exists():
                raise FileNotFoundError(f"PDF file not found: {pdf_path}")

            with pdfplumber.open(pdf_path) as pdf:
                return self._extract_from_pdf(pdf)

        except Exception as e:
            # Giữ behaviour log lỗi giống file 0fa7...
            self.logger.error(f"Error extracting TOC: {str(e)}")
            raise

    def extract_from_binary(self, pdf_data: bytes) -> List[Dict]:
        """
        API để nhận bytes PDF (ví dụ đọc từ DB hay từ upload của backend).
        """
        from io import BytesIO
        try:
            self.logger.info("Starting optimized TOC extraction from binary data")
            with pdfplumber.open(BytesIO(pdf_data)) as pdf:
                return self._extract_from_pdf(pdf)
        except Exception as e:
            self.logger.error(f"Error extracting TOC from binary: {str(e)}")
            raise

    def _extract_from_pdf(self, pdf) -> List[Dict]:
        """
        Core logic: chạy trên đối tượng pdfplumber.PDF đã mở.
        Giữ nguyên các bước xử lý của extract_toc(...) trong file 0fa7...
        """
        # Step 1: Find TOC pages
        toc_pages = self._find_toc_pages(pdf)
        if not toc_pages:
            self.logger.warning("No TOC pages found")
            return []

        self.logger.info(f"TOC pages found: {[p + 1 for p in toc_pages]}")

        # Step 2: Extract raw text from all TOC pages
        raw_text = self._extract_raw_text(pdf, toc_pages)

        if self.debug:
            self.logger.debug("Raw extracted text:")
            self.logger.debug(raw_text[:2000] + "..." if len(raw_text) > 2000 else raw_text)

        # Step 3: Parse with comprehensive patterns
        toc_items = self._parse_with_comprehensive_patterns(raw_text)

        # Step 4: Basic cleanup
        final_items = self._cleanup_and_sort(toc_items)

        self.logger.info(f"Successfully extracted {len(final_items)} TOC items")
        return final_items

    # Backwards-compatible tên hàm cũ
    def extract_toc(self, pdf_path: str) -> List[Dict]:
        """
        Giữ lại cho code/CLI cũ:
            toc_items = extractor.extract_toc(path)
        Nội bộ gọi extract_from_path() để tránh trùng logic.
        """
        return self.extract_from_path(pdf_path)

    # ------------------------------------------------------------------
    # Các hàm con bên dưới giữ nguyên logic của file 0fa7...
    # ------------------------------------------------------------------
    def _find_toc_pages(self, pdf) -> List[int]:
        """Find pages containing TOC."""
        toc_pages = []
        search_limit = min(20, len(pdf.pages))

        for i in range(search_limit):
            try:
                page = pdf.pages[i]
                text = page.extract_text() or ""

                # Check for TOC keywords
                has_keyword = any(re.search(keyword, text, re.IGNORECASE)
                                  for keyword in self.toc_keywords)

                # Check for TOC-like patterns
                has_dots = len(re.findall(r'\.{2,}', text)) >= 5
                has_ellipsis = len(re.findall(r'…{2,}', text)) >= 5
                has_chapters = len(re.findall(r'Chương\s+\d+', text, re.IGNORECASE)) >= 1
                has_numbering = len(re.findall(r'^\s*\d+\.\d+', text, re.MULTILINE)) >= 3

                is_toc_like = has_dots or has_ellipsis or (has_chapters and has_numbering)

                if has_keyword or is_toc_like:
                    toc_pages.append(i)
                    self.logger.debug(f"TOC detected on page {i + 1}")

                    # Scan a few more pages for continuation
                    for j in range(i + 1, min(i + 8, len(pdf.pages))):
                        if j not in toc_pages:
                            next_page = pdf.pages[j]
                            next_text = next_page.extract_text() or ""

                            # Check if continuation
                            next_dots = len(re.findall(r'\.{2,}', next_text))
                            next_ellipsis = len(re.findall(r'…{2,}', next_text))
                            next_numbering = len(re.findall(r'^\s*\d+\.\d+', next_text, re.MULTILINE))

                            if next_dots >= 3 or next_ellipsis >= 3 or next_numbering >= 2:
                                toc_pages.append(j)
                                self.logger.debug(f"TOC continuation on page {j + 1}")
                            elif j > i + 2:  # Stop after 2 pages without TOC content
                                break
                    break

            except Exception as e:
                self.logger.warning(f"Error processing page {i + 1}: {str(e)}")
                continue

        return sorted(set(toc_pages))

    def _extract_raw_text(self, pdf, page_numbers: List[int]) -> str:
        """Extract raw text from TOC pages."""
        all_text = []

        for page_idx in page_numbers:
            try:
                page = pdf.pages[page_idx]
                text = page.extract_text() or ""
                all_text.append(text)
            except Exception as e:
                self.logger.warning(f"Error extracting from page {page_idx + 1}: {str(e)}")
                continue

        return "\n".join(all_text)

    def _parse_with_comprehensive_patterns(self, text: str) -> List[TOCItem]:
        """Parse text with comprehensive pattern matching."""
        items: List[TOCItem] = []
        lines = text.split('\n')

        # Enhanced patterns to catch more variations (giống file 0fa7, có thêm dots_spaced)
        patterns = [
            # Pattern 0: Dot leader cho phép có khoảng trắng giữa các dấu chấm / ellipsis
            (r"^(.+?)(?:[.\u2026]\s*){2,}\s*(\d+)\s*$", "dots_spaced"),
            # Pattern 1: Standard dots with page numbers (more flexible)
            (r"^(.+?)[\.\…]{2,}\s*(\d+)\s*$", "dots"),
            # Pattern 2: Any repeating dots/periods
            (r"^(.+?)[\.]{3,}\s*(\d+)\s*$", "dots_simple"),
            # Pattern 3: Ellipsis (…) with page numbers
            (r"^(.+?)…{2,}\s*(\d+)\s*$", "ellipsis"),
            # Pattern 4: Mixed dots and ellipsis
            (r"^(.+?)(?:\.{2,}|…{2,})\s*(\d+)\s*$", "mixed"),
            # Pattern 5: Numbered sections with any separator
            (r"^(\d+(?:\.\d+)*\.?\s+[^.\…\d]{3,}?)[\.\…]{2,}\s*(\d+)\s*$", "numbered"),
            # Pattern 6: Chapter headers
            (r"^(Chương\s+\d+\.?[^.\…]{5,}?)(?:\.{2,}|…{2,})\s*(\d+)\s*$", "chapter"),
            # Pattern 7: Simple numbering without many separators
            (r"^(\d+\.\d+(?:\.\d+)*\s+[^.\…\d]{5,}?)\s+(\d+)\s*$", "simple_numbered"),
            # Pattern 8: Special for section numbers like 4.1 with various dot types
            (r"^(\d+\.\d+\s+[^.\…]+?)[\.\…]+\s*(\d+)\s*$", "section_dots"),
            # Pattern 9: Fallback for any line ending with isolated number
            (r"^(.+?)\s+(\d+)\s*$", "fallback"),
        ]

        for line_num, line in enumerate(lines):
            original_line = line
            line = line.strip()

            # Skip empty or very short lines
            if len(line) < 3:
                continue

            # Skip obvious non-TOC lines
            if self._should_skip_line(line):
                continue

            # Debug logging for lines that look like TOC entries
            if re.match(r'^\d+\.\d+\s+', line):
                self.logger.debug(f"Processing potential TOC line: {line[:50]}...")

            # Try each pattern
            matched = False
            for pattern, pattern_type in patterns:
                match = re.search(pattern, line)
                if match:
                    title_raw = match.group(1).strip()
                    page_str = match.group(2).strip()

                    # Clean title
                    title = self._clean_title(title_raw)

                    # Skip if title too short after cleaning
                    if len(title) < 2:
                        continue

                    # Convert page number
                    try:
                        page_num = int(page_str)
                    except ValueError:
                        continue

                    # Skip unreasonable page numbers
                    if page_num < 1 or page_num > 1000:
                        continue

                    # Determine level
                    level = self._determine_level(title, original_line)

                    # For fallback pattern, be more selective
                    if pattern_type == 'fallback':
                        # Check if line has dots or looks like TOC
                        if '.' not in line and '…' not in line:
                            # Only accept if it has clear section numbering
                            if not re.match(r'^\d+(\.\d+)*\s+', title):
                                continue

                    item = TOCItem(
                        title=title,
                        page=page_num,
                        level=level,
                        raw_line=original_line
                    )

                    items.append(item)
                    matched = True
                    self.logger.debug(f"Matched ({pattern_type}): {title} -> {page_num}")
                    break

            # If no match but looks like a numbered section, try harder
            if not matched and re.match(r'^\d+\.\d+\s+', line):
                # Try to extract manually (pattern giống file 0fa7)
                parts = re.split(r"(?:[.\u2026]\s*){2,}(?=\s*\d+\s*$)", line)
                if len(parts) == 2:
                    title = self._clean_title(parts[0])
                    try:
                        page_num = int(parts[1].strip())
                        if 1 <= page_num <= 1000:
                            level = self._determine_level(title, original_line)
                            item = TOCItem(
                                title=title,
                                page=page_num,
                                level=level,
                                raw_line=original_line
                            )
                            items.append(item)
                            self.logger.debug(f"Manual extract: {title} -> {page_num}")
                    except ValueError:
                        pass

            # Special handling for standalone section headers
            if not matched:
                if self._is_section_header(line):
                    # Look for page number in context
                    page_num = self._find_page_in_context(lines, line_num)
                    if page_num:
                        item = TOCItem(
                            title=line.strip(),
                            page=page_num,
                            level=0,
                            raw_line=original_line
                        )
                        items.append(item)
                        self.logger.debug(f"Section header: {line.strip()} -> {page_num}")

        return items

    def _should_skip_line(self, line: str) -> bool:
        """Check if line should be skipped - more selective."""
        skip_patterns = [
            r'^\s*MỤC\s*LỤC\s*$',
            r'^\s*CONTENTS?\s*$',
            r'^\s*Trang\s*\d*\s*$',
            r'^\s*Page\s*\d*\s*$',
            r'^\s*\d+\s*$',  # Just numbers (no dots)
            r'^\s*[ivxlc]+\s*$',  # Roman numerals only
            r'^\s*Hình\s+\d+',  # Figure captions
            r'^\s*Bảng\s+\d+',  # Table captions
        ]

        # Don't skip lines that start with section numbers like "4.1"
        if re.match(r'^\d+\.\d+\s+', line):
            return False

        return any(re.match(pattern, line, re.IGNORECASE) for pattern in skip_patterns)

    def _clean_title(self, title: str) -> str:
        """Clean up title text - improved version."""
        # Remove various types of dots and ellipsis but preserve the text
        title = re.sub(r'[\.\…]+$', '', title)  # Remove trailing dots
        title = re.sub(r'[\.\…]{3,}', ' ', title)  # Replace long dots with space

        # Normalize whitespace
        title = re.sub(r'\s+', ' ', title)

        # Remove trailing punctuation and whitespace
        title = re.sub(r'[,:;!\s]+$', '', title)

        # Remove leading/trailing whitespace
        return title.strip()

    def _determine_level(self, title: str, full_line: str) -> int:
        """Determine hierarchical level."""
        # Count leading whitespace
        leading_spaces = len(full_line) - len(full_line.lstrip())

        # Check numbering pattern
        if re.match(r'Chương\s+\d+', title, re.IGNORECASE):
            return 0
        elif re.match(r'\d+\.\d+\.\d+\.\d+', title):
            return 4
        elif re.match(r'\d+\.\d+\.\d+', title):
            return 3
        elif re.match(r'\d+\.\d+', title):
            return 2
        elif re.match(r'\d+\.', title):
            return 1
        else:
            # Use indentation
            if leading_spaces > 20:
                return 3
            elif leading_spaces > 10:
                return 2
            elif leading_spaces > 5:
                return 1
            else:
                return 0

    def _is_likely_toc_item(self, title: str, line: str) -> bool:
        """Check if this is likely a TOC item (for fallback pattern)."""
        # Should have some reasonable length
        if len(title.strip()) < 5:
            return False

        # Should not be all caps unless it's a chapter/section
        if title.isupper() and not re.search(r'CHƯƠNG|PHẦN|CHAPTER', title):
            return False

        # Should not look like a figure or table caption
        if re.match(r'Hình\s+\d+|Bảng\s+\d+', title, re.IGNORECASE):
            return False

        # Should have some structure indicators
        has_numbering = bool(re.search(r'\d+\.\d+', title))
        has_keywords = bool(re.search(r'Chương|phần|mục|bước|giai đoạn', title, re.IGNORECASE))

        return has_numbering or has_keywords

    def _is_section_header(self, line: str) -> bool:
        """Check if line is a section header."""
        # Giữ pattern của file 0fa7 (có thêm 'Lời cam đoan')
        section_patterns = [
            r'DANH\s+SÁCH\s+HÌNH\s+(?:VẼ|ẢNH)',
            r'DANH\s+SÁCH\s+BẢNG\s+BIỂU',
            r'TÀI\s+LIỆU\s+THAM\s+KHẢO',
            r'PHỤ\s+LỤC',
            r'Lời\s+cam\s+đoan',
            r'DANH\s+MỤC\s+TỪ\s+VIẾT\s+TẮT'
        ]

        return any(re.search(pattern, line, re.IGNORECASE) for pattern in section_patterns)

    def _find_page_in_context(self, lines: List[str], current_idx: int) -> Optional[int]:
        """Find page number near current line."""
        # Check current line for any numbers
        current_line = lines[current_idx]
        numbers = re.findall(r'\b(\d+)\b', current_line)
        for num_str in numbers:
            num = int(num_str)
            if 1 <= num <= 1000:
                return num

        # Check next few lines
        for i in range(current_idx + 1, min(current_idx + 5, len(lines))):
            line = lines[i].strip()
            if re.match(r'^\s*(\d+)\s*$', line):
                return int(line.strip())

        return None

    def _cleanup_and_sort(self, items: List[TOCItem]) -> List[Dict]:
        """Clean up and sort TOC items."""
        if not items:
            return []

        # Convert to dict format
        item_dicts: List[Dict] = []
        for item in items:
            item_dict = {
                'title': item.title,
                'page': item.page,
                'level': item.level,
                'raw_text': item.raw_line
            }
            item_dicts.append(item_dict)

        # Remove duplicates (same title and page)
        seen = set()
        unique_items: List[Dict] = []
        for item in item_dicts:
            # Normalize title for comparison
            title_normalized = re.sub(r'\s+', ' ', item['title'].lower().strip())
            key = (title_normalized, item['page'])
            if key not in seen:
                seen.add(key)
                unique_items.append(item)

        # Sort by page number
        unique_items.sort(key=lambda x: x['page'])

        self.logger.info(f"Cleanup: {len(items)} -> {len(unique_items)} items")
        return unique_items

    # ------------------------------------------------------------------
    # Helpers cho output (giống file 5847e1e4-...)
    # ------------------------------------------------------------------
    def save_toc(self, toc_items: List[Dict], output_path: str, format: str = 'json'):
        """Save TOC to file."""
        try:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)

            if format.lower() == 'json':
                with open(output_path, 'w', encoding='utf-8') as f:
                    json.dump(toc_items, f, ensure_ascii=False, indent=2)
            elif format.lower() == 'txt':
                with open(output_path, 'w', encoding='utf-8') as f:
                    f.write("TABLE OF CONTENTS\n")
                    f.write("=" * 50 + "\n\n")
                    for item in toc_items:
                        indent = "  " * item['level']
                        f.write(f"{indent}{item['title']} ... {item['page']}\n")
            elif format.lower() in ['md', 'markdown']:
                with open(output_path, 'w', encoding='utf-8') as f:
                    f.write("# Table of Contents\n\n")
                    for item in toc_items:
                        level = min(item['level'] + 1, 6)
                        header = "#" * level
                        f.write(f"{header} {item['title']}\n")
                        f.write(f"*Page {item['page']}*\n\n")

            self.logger.info(f"TOC saved to: {output_path}")

        except Exception as e:
            self.logger.error(f"Error saving TOC: {str(e)}")
            raise

    def print_toc(self, toc_items: List[Dict]):
        """
        Print TOC to console.

        Giữ style gọn giống file 5847... (không in banner),
        để dùng khi debug nhanh.
        """
        if not toc_items:
            print("No TOC items found.")
            return

        for item in toc_items:
            indent = "  " * item["level"]
            print(f"{indent}{item['title']} ... {item['page']}")

    def to_plain_toc_lines(self, toc_items: List[Dict]) -> List[str]:
        """
        Trả về danh sách dòng TOC dạng text đơn giản:
            "  1.2.3 Tiêu đề ... 12"
        """
        lines: List[str] = []
        for it in toc_items:
            indent = "  " * it["level"]
            lines.append(f"{indent}{it['title']} ... {it['page']}")
        return lines


# ----------------------------------------------------------------------
# CLI giống file 0fa7..., nhưng dùng extract_from_path() bên trên
# ----------------------------------------------------------------------
def main() -> int:
    """Command line interface."""
    parser = argparse.ArgumentParser(
        description="Optimized PDF Table of Contents Extractor",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python optimized_toc_extractor.py document.pdf
  python optimized_toc_extractor.py document.pdf --output toc.json --format json
  python optimized_toc_extractor.py document.pdf --debug
        """
    )

    parser.add_argument('pdf_file', help='Path to PDF file')
    parser.add_argument('--output', '-o', help='Output file path')
    parser.add_argument('--format', '-f', choices=['json', 'txt', 'markdown'],
                        default='json', help='Output format (default: json)')
    parser.add_argument('--debug', '-d', action='store_true',
                        help='Enable debug logging')

    args = parser.parse_args()

    try:
        # Initialize extractor
        extractor = OptimizedTOCExtractor(debug=args.debug)

        # Extract TOC (giờ dùng extract_from_path, nhưng vẫn tương thích)
        toc_items = extractor.extract_from_path(args.pdf_file)

        if not toc_items:
            print("No table of contents found in the PDF.")
            return 1

        # Print to console
        extractor.print_toc(toc_items)

        # Save to file if requested
        if args.output:
            extractor.save_toc(toc_items, args.output, args.format)

        return 0

    except FileNotFoundError as e:
        print(f"Error: {e}")
        return 1
    except Exception as e:
        print(f"Unexpected error: {e}")
        if args.debug:
            import traceback
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
