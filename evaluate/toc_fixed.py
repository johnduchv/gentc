#!/usr/bin/env python3
"""
Script để đánh giá độ khớp giữa TOC trong Act/toc và benchmark/toc
"""
import os
import re
from typing import List, Tuple, Dict, Any
from dataclasses import dataclass
import difflib

try:
    from rapidfuzz import fuzz
    def fuzzy_ratio(a: str, b: str) -> float:
        return fuzz.token_set_ratio(a, b) / 100.0
except ImportError:
    def fuzzy_ratio(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio()

@dataclass
class TOCEntry:
    """Đại diện cho một entry trong TOC"""
    numbering: str
    title: str
    page: int
    raw_line: str
    
    def __str__(self):
        return f"{self.numbering} {self.title} ... {self.page}"

@dataclass
class MatchResult:
    """Kết quả so sánh giữa hai TOC entries"""
    act_entry: TOCEntry
    benchmark_entry: TOCEntry
    similarity_score: float
    match_type: str  # 'exact', 'fuzzy', 'partial', 'none'

class TOCEvaluator:
    """Class để đánh giá độ khớp giữa các file TOC"""
    
    def __init__(self, act_dir: str, benchmark_dir: str):
        self.act_dir = act_dir
        self.benchmark_dir = benchmark_dir
        
    def parse_toc_file(self, file_path: str) -> List[TOCEntry]:
        """Parse file TOC thành danh sách TOCEntry"""
        entries = []
        
        with open(file_path, 'r', encoding='utf-8') as f:
            for line_num, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                    
                # Parse line format: "numbering title ... page"
                # Hỗ trợ nhiều format khác nhau
                entry = self._parse_toc_line(line, line_num)
                if entry:
                    entries.append(entry)
        
        return entries
    
    def _parse_toc_line(self, line: str, line_num: int) -> TOCEntry:
            """Parse một dòng TOC (robust cho dot-leader unicode như '…')"""
            # Normalize whitespace (giữ nguyên nội dung nhưng gom tab/khoảng trắng)
            line = re.sub(r'\s+', ' ', line.strip())
            if not line:
                return None

            # Luôn ưu tiên bắt số trang ở cuối dòng (digits at end)
            m = re.search(r'(\d+)\s*$', line)
            if not m:
                return None

            page = int(m.group(1))
            title_part = line[:m.start()].rstrip()

            # Cắt bỏ các ký tự leader/phân cách giữa title và page:
            # ví dụ "……27", "..... 27", "…...27"
            title_part = re.sub(r'[\.\s…·•_‥]+$', '', title_part).strip()
            if not title_part:
                return None

            # Tách numbering và title
            numbering, title = self._extract_numbering_and_title(title_part)

            return TOCEntry(
                numbering=numbering,
                title=title,
                page=page,
                raw_line=line
            )

    def _extract_numbering_and_title(self, text: str) -> Tuple[str, str]:
        """Tách numbering và title từ text"""
        # Pattern cho numbering: "1.1", "Chương 1", "1.1.1", etc.
        numbering_patterns = [
            # "Chương 1 Title", "Chương 1. Title", "Chương 1:Title", "Chương 6: ..."
            r'^(Chương\s+\d+)\s*[:\.]?\s*(.*)$',

            # "1.1 Title", "1.1.Title", "6.1Mục..." (không có dấu cách)
            r'^(\d+(?:\.\d+)+)\.?\s*(.*)$',

            # "1 Title" (thường vẫn có dấu cách)
            r'^(\d+)\.?\s+(.*)$',
        ]
        
        for pattern in numbering_patterns:
            match = re.match(pattern, text)
            if match:
                numbering = match.group(1).strip()
                title = match.group(2).strip()
                return numbering, title
        
        # Nếu không có numbering, trả về toàn bộ text làm title
        return "", text
    
    def normalize_text(self, text: str) -> str:
        """Chuẩn hóa text để so sánh"""
        # Loại bỏ dấu câu và khoảng trắng thừa
        text = re.sub(r'[^\w\s]', '', text)
        text = re.sub(r'\s+', ' ', text)
        return text.strip().lower()
    
    def add_spaces_to_vietnamese(self, text: str) -> str:
        """Thêm dấu cách vào text tiếng Việt bị dính"""
        # Danh sách các từ tiếng Việt phổ biến
        vietnamese_words = [
            'mô', 'tả', 'bối', 'cảnh', 'những', 'sản', 'phẩm', 'tương', 'tự',
            'xác', 'định', 'bài', 'toán', 'động', 'cơ', 'thực', 'hiện',
            'hệ', 'thống', 'kiến', 'thức', 'nền', 'tảng', 'công', 'nghệ',
            'sử', 'dụng', 'xây', 'dựng', 'backend', 'frontend', 'ai',
            'thu', 'thập', 'phân', 'tích', 'đặc', 'tả', 'yêu', 'cầu',
            'đối', 'tượng', 'chức', 'năng', 'phi', 'các', 'ca', 'sử',
            'biểu', 'đồ', 'hoạt', 'động', 'tổng', 'kết', 'chương',
            'thiết', 'kế', 'kiến', 'trúc', 'tuần', 'tự', 'cơ', 'sở',
            'dữ', 'liệu', 'lược', 'đồ', 'collection', 'và', 'bảng',
            'của', 'xây', 'dựng', 'cơ', 'sở', 'lý', 'thuyết',
            'thuật', 'toán', 'bm42', 'tổng', 'quan', 'về', 'rag',
            'hybrid', 'search', 'reranker', 'contextual', 'compressor',
            'giới', 'thiệu', 'thành', 'phần', 'kỹ', 'thuật', 'mô',
            'hình', 'được', 'tinh', 'chỉnh', 'dữ', 'liệu', 'prompt',
            'cài', 'đặt', 'tham', 'số', 'llm', 'pipeline', 'thu',
            'giao', 'diện', 'mô', 'tả', 'mobile', 'web', 'kiểm',
            'thử', 'chatbot', 'kết', 'luận', 'và', 'các', 'ca', 'sử',
            'đặt', 'vấn', 'đề', 'mục', 'tiêu', 'của', 'đề', 'tài',
            'cấu', 'trúc', 'của', 'báo', 'cáo', 'mô', 'tả', 'hệ',
            'thống', 'tương', 'tự', 'lý', 'do', 'phát', 'triển',
            'tổng', 'quan', 'về', 'hệ', 'thống', 'đối', 'tượng',
            'sử', 'dụng', 'từ', 'điển', 'thuật', 'ngữ', 'tài', 'liệu',
            'tham', 'khảo', 'quy', 'trình', 'phát', 'triển', 'phần',
            'mềm', 'từ', 'phân', 'tích', 'đến', 'triển', 'khai',
            'linh', 'hoạt', 'dễ', 'mở', 'rộng', 'tinh', 'gọn', 'nhưng',
            'hiệu', 'quả', 'kiến', 'thức', 'nền', 'tảng', 'đã', 'áp',
            'dụng', 'danh', 'sách', 'các', 'tác', 'nhân', 'biểu', 'đồ',
            'các', 'ca', 'sử', 'dụng', 'tổng', 'quan', 'người', 'dùng',
            'quản', 'trị', 'viên', 'quy', 'trình', 'sử', 'dụng', 'phần',
            'mềm', 'tạo', 'chỉnh', 'sửa', 'xóa', 'và', 'phân', 'loại',
            'công', 'việc', 'đăng', 'ký', 'tự', 'động', 'thông', 'báo',
            'tạo', 'nhắc', 'hẹn', 'chỉnh', 'sửa', 'thông', 'tin', 'tài',
            'khoản', 'speedtotext', 'phân', 'tích', 'sản', 'phẩm', 'và',
            'thiết', 'kế', 'hệ', 'thống', 'tổng', 'quan', 'sản', 'phẩm',
            'chức', 'năng', 'của', 'sản', 'phẩm', 'biểu', 'đồ', 'tuần',
            'tự', 'của', 'phần', 'mềm', 'quản', 'lý', 'thời', 'gian',
            'đăng', 'ký', 'tài', 'khoản', 'đăng', 'nhập', 'thay', 'đổi',
            'thông', 'tin', 'tài', 'khoản', 'xóa', 'tài', 'khoản', 'cài',
            'đặt', 'lại', 'mật', 'khẩu', 'thông', 'tin', 'cá', 'nhân',
            'và', 'lịch', 'của', 'người', 'dùng', 'hiển', 'thị', 'lịch',
            'và', 'sự', 'kiện', 'chức', 'năng', 'thông', 'báo', 'truy',
            'vấn', 'dữ', 'liệu', 'services', 'quên', 'mật', 'khẩu',
            'xây', 'dựng', 'ai', 'công', 'nghệ', 'sử', 'dụng', 'phương',
            'pháp', 'áp', 'dụng', 'thành', 'phần', 'đại', 'diện', 'cho',
            'ai', 'ví', 'dụ', 'minh', 'họa', 'kết', 'luận', 'kiểm', 'thử',
            'hệ', 'thống', 'mục', 'tiêu', 'kiểm', 'thử', 'phương', 'pháp',
            'kiểm', 'thử', 'yêu', 'cầu', 'chức', 'năng', 'yêu', 'cầu',
            'phi', 'chức', 'năng', 'kiểm', 'thử', 'ai', 'tổng', 'kết'
        ]
        
        # Sắp xếp theo độ dài giảm dần để ưu tiên từ dài hơn
        vietnamese_words.sort(key=len, reverse=True)
        
        result = text
        for word in vietnamese_words:
            # Tìm pattern như "tảbối" và thay bằng "tả bối"
            pattern = f'({word})(?=[a-zàáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ])'
            result = re.sub(pattern, r'\1 ', result, flags=re.IGNORECASE)
        
        # Làm sạch khoảng trắng thừa
        result = re.sub(r'\s+', ' ', result).strip()
        
        return result
    
    def remove_spaces_from_vietnamese(self, text: str) -> str:
        """Loại bỏ dấu cách khỏi text tiếng Việt"""
        # Loại bỏ tất cả khoảng trắng
        return re.sub(r'\s+', '', text)
    
    def normalize_for_comparison(self, text: str) -> str:
        """Chuẩn hóa text để so sánh - chọn cách thêm dấu cách vào từ bị dính"""
        # 1. Thêm dấu cách vào text tiếng Việt bị dính
        spaced_text = self.add_spaces_to_vietnamese(text)
        
        # 2. Chuẩn hóa cơ bản (loại bỏ dấu câu, khoảng trắng thừa)
        normalized = self.normalize_text(spaced_text)
        
        return normalized
    
    def find_best_match(self, act_entry: TOCEntry, benchmark_entries: List[TOCEntry]) -> MatchResult:
        """Tìm match tốt nhất cho một act_entry trong benchmark_entries"""
        best_match = None
        best_score = 0.0
        best_type = "none"
        
        # Chuẩn hóa text của act_entry trước
        act_title_normalized = self.normalize_for_comparison(act_entry.title)
        act_numbering_normalized = self.normalize_for_comparison(act_entry.numbering)
        
        for bench_entry in benchmark_entries:
            # So sánh exact match trước
            if (act_entry.numbering == bench_entry.numbering and 
                act_entry.title.lower() == bench_entry.title.lower()):
                return MatchResult(act_entry, bench_entry, 1.0, "exact")
            
            # Chuẩn hóa text của benchmark_entry
            bench_title_normalized = self.normalize_for_comparison(bench_entry.title)
            bench_numbering_normalized = self.normalize_for_comparison(bench_entry.numbering)
            
            # So sánh fuzzy match với text đã chuẩn hóa
            title_similarity = fuzzy_ratio(act_title_normalized, bench_title_normalized)
            numbering_similarity = fuzzy_ratio(act_numbering_normalized, bench_numbering_normalized)
            
            # Tính điểm tổng hợp
            if act_entry.numbering and bench_entry.numbering:
                combined_score = (title_similarity * 0.7 + numbering_similarity * 0.3)
            else:
                combined_score = title_similarity
            
            if combined_score > best_score:
                best_score = combined_score
                best_match = bench_entry
                
                if combined_score >= 0.9:
                    best_type = "fuzzy"
                elif combined_score >= 0.6:
                    best_type = "partial"
                else:
                    best_type = "none"
        
        if best_match and best_score >= 0.6:
            return MatchResult(act_entry, best_match, best_score, best_type)
        else:
            return MatchResult(act_entry, None, 0.0, "none")
    
    def evaluate_toc_files(self, file_id: str) -> Dict[str, Any]:
        """Đánh giá độ khớp giữa hai file TOC"""
        act_file = os.path.join(self.act_dir, f"{file_id}.txt")
        benchmark_file = os.path.join(self.benchmark_dir, f"{file_id}.txt")
        
        if not os.path.exists(act_file):
            return {"error": f"Act file not found: {act_file}"}
        
        if not os.path.exists(benchmark_file):
            return {"error": f"Benchmark file not found: {benchmark_file}"}
        
        # Parse files
        act_entries = self.parse_toc_file(act_file)
        benchmark_entries = self.parse_toc_file(benchmark_file)
        
        if not act_entries:
            return {"error": "No entries found in act file"}
        
        if not benchmark_entries:
            return {"error": "No entries found in benchmark file"}
        
        # Tìm matches
        matches = []
        unmatched_act = []
        
        for act_entry in act_entries:
            match_result = self.find_best_match(act_entry, benchmark_entries)
            if match_result.benchmark_entry:
                matches.append(match_result)
            else:
                unmatched_act.append(act_entry)
        
        # Tính toán thống kê
        total_act = len(act_entries)
        total_benchmark = len(benchmark_entries)
        matched_count = len(matches)
        
        exact_matches = len([m for m in matches if m.match_type == "exact"])
        fuzzy_matches = len([m for m in matches if m.match_type == "fuzzy"])
        partial_matches = len([m for m in matches if m.match_type == "partial"])
        
        # Tính phần trăm
        match_percentage = (matched_count / total_act) * 100 if total_act > 0 else 0
        exact_percentage = (exact_matches / total_act) * 100 if total_act > 0 else 0
        
        # Tính điểm trung bình
        avg_similarity = sum(m.similarity_score for m in matches) / len(matches) if matches else 0
        # Coverage benchmark (để tính unmatched_benchmark / recall)
        bench_index = {id(b): i for i, b in enumerate(benchmark_entries)}
        matched_bench_idx = set()
        for m in matches:
            be = m.benchmark_entry
            if be is None:
                continue
            i = bench_index.get(id(be))
            if i is not None:
                matched_bench_idx.add(i)

        matched_benchmark_entries = len(matched_bench_idx)
        unmatched_benchmark = [benchmark_entries[i] for i in range(len(benchmark_entries)) if i not in matched_bench_idx]
        unmatched_benchmark_entries = len(unmatched_benchmark)

        recall_percentage = (matched_benchmark_entries / total_benchmark) * 100 if total_benchmark > 0 else 0
        overall_score = (match_percentage + recall_percentage) / 2

        
        return {
            "file_id": file_id,
            "total_act_entries": total_act,
            "total_benchmark_entries": total_benchmark,
            "matched_entries": matched_count,
            "unmatched_act_entries": len(unmatched_act),
            "match_percentage": round(match_percentage, 2),
            "exact_matches": exact_matches,
            "fuzzy_matches": fuzzy_matches,
            "partial_matches": partial_matches,
            "exact_percentage": round(exact_percentage, 2),
            "average_similarity": round(avg_similarity, 3),
            "matched_benchmark_entries": matched_benchmark_entries,
            "unmatched_benchmark_entries": unmatched_benchmark_entries,
            "recall_percentage": round(recall_percentage, 2),
            "overall_score": round(overall_score, 2),
            "matches": [
                {
                    "act": str(m.act_entry),
                    "benchmark": str(m.benchmark_entry),
                    "similarity": round(m.similarity_score, 3),
                    "type": m.match_type
                }
                for m in matches
            ],
            "unmatched": [str(entry) for entry in unmatched_act],
            "unmatched_benchmark": [str(entry) for entry in unmatched_benchmark]
        }
    
    def evaluate_all_files(self) -> Dict[str, Any]:
        """Đánh giá tất cả các file TOC"""
        results = {}
        
        # Tìm tất cả file trong act_dir
        if not os.path.exists(self.act_dir):
            return {"error": f"Act directory not found: {self.act_dir}"}
        
        act_files = [f for f in os.listdir(self.act_dir) if f.endswith('.txt')]
        
        if not act_files:
            return {"error": "No TOC files found in act directory"}
        
        total_match_percentage = 0
        total_exact_percentage = 0
        total_files = 0
        
        for act_file in sorted(act_files):
            file_id = os.path.splitext(act_file)[0]
            result = self.evaluate_toc_files(file_id)
            
            if "error" not in result:
                total_match_percentage += result["match_percentage"]
                total_exact_percentage += result["exact_percentage"]
                total_files += 1
            
            results[file_id] = result
        
        # Tính trung bình
        if total_files > 0:
            results["summary"] = {
                "total_files_evaluated": total_files,
                "average_match_percentage": round(total_match_percentage / total_files, 2),
                "average_exact_percentage": round(total_exact_percentage / total_files, 2)
            }
        
        return results

def main():
    """Hàm main để chạy đánh giá"""
    import argparse
    
    parser = argparse.ArgumentParser(description="Đánh giá độ khớp giữa TOC files")
    parser.add_argument("--act-dir", default="Act/toc", help="Thư mục chứa TOC files từ Act")
    parser.add_argument("--benchmark-dir", default="benchmark/toc", help="Thư mục chứa TOC files benchmark")
    parser.add_argument("--file-id", help="Chỉ đánh giá file cụ thể (ví dụ: 1, 2, 3)")
    parser.add_argument("--output", help="File output JSON (tùy chọn)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Hiển thị chi tiết")
    
    args = parser.parse_args()
    
    evaluator = TOCEvaluator(args.act_dir, args.benchmark_dir)
    
    if args.file_id:
        # Đánh giá file cụ thể
        result = evaluator.evaluate_toc_files(args.file_id)
        
        if "error" in result:
            print(f"Loi: {result['error']}")
            return
        
        print(f"\n=== KET QUA DANH GIA FILE {args.file_id} ===")
        print(f"Tong so entries trong Act: {result['total_act_entries']}")
        print(f"Tong so entries trong Benchmark: {result['total_benchmark_entries']}")
        print(f"So entries khop: {result['matched_entries']}")
        print(f"Phan tram khop: {result['match_percentage']}%")
        print(f"Phan tram khop chinh xac: {result['exact_percentage']}%")
        print(f"Diem tuong dong trung binh: {result['average_similarity']}")
        
        if args.verbose:
            print(f"\n=== CHI TIET MATCHES ===")
            for i, match in enumerate(result['matches'], 1):
                print(f"{i}. {match['type'].upper()}: {match['similarity']}")
                # Tránh lỗi Unicode bằng cách encode
                try:
                    print(f"   Act: {match['act']}")
                    print(f"   Benchmark: {match['benchmark']}")
                except UnicodeEncodeError:
                    print(f"   Act: {match['act'].encode('ascii', 'ignore').decode()}")
                    print(f"   Benchmark: {match['benchmark'].encode('ascii', 'ignore').decode()}")
                print()
            
            if result['unmatched']:
                print(f"=== ENTRIES KHONG KHOP ===")
                for i, entry in enumerate(result['unmatched'], 1):
                    try:
                        print(f"{i}. {entry}")
                    except UnicodeEncodeError:
                        print(f"{i}. {entry.encode('ascii', 'ignore').decode()}")
    
    else:
        # Đánh giá tất cả files
        results = evaluator.evaluate_all_files()
        
        if "error" in results:
            print(f"Loi: {results['error']}")
            return
        
        print(f"\n=== KET QUA DANH GIA TONG QUAN ===")
        if "summary" in results:
            summary = results["summary"]
            print(f"Tong so files danh gia: {summary['total_files_evaluated']}")
            print(f"Phan tram khop trung binh: {summary['average_match_percentage']}%")
            print(f"Phan tram khop chinh xac trung binh: {summary['average_exact_percentage']}%")
        
        print(f"\n=== CHI TIET TUNG FILE ===")
        for file_id, result in results.items():
            if file_id == "summary":
                continue
            if "error" in result:
                print(f"File {file_id}: LOI - {result['error']}")
            else:
                print(f"File {file_id}: {result['match_percentage']}% khop ({result['matched_entries']}/{result['total_act_entries']})")
    
    # Lưu kết quả nếu có output file
    if args.output:
        import json
        # Lấy results từ context phù hợp
        if args.file_id:
            results = result
        else:
            results = results  # results đã được định nghĩa trong else block
        
        with open(args.output, 'w', encoding='utf-8') as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"\nKet qua da duoc luu vao: {args.output}")

if __name__ == "__main__":
    main()

"""

python evaluate/toc.py --act-dir "D:\extractv3\Act\toc\" --benchmark-dir "D:\extractv3\benchmark\toc\" --file-id "4" --output "D:/extractv3/evaluate/output/results4.json"


# Đánh giá tất cả files
python evaluate/toc.py --output D:/extractv3/evaluate/output/all_results.json

# Đánh giá file cụ thể khác
python evaluate/toc.py --file-id 2 --output D:/extractv3/evaluate/output/results2.json

# Chỉ xem kết quả không lưu file
python evaluate/toc.py --file-id 1
"""
