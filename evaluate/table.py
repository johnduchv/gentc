#!/usr/bin/env python3
"""
Script để đánh giá độ khớp giữa các file JSON table trong Act và Benchmark
"""

import argparse
import os
import json
import re
from typing import Dict, List, Any, Tuple, Optional
from rapidfuzz import fuzz
from dataclasses import dataclass

@dataclass
class TableMatchResult:
    """Kết quả so sánh một table"""
    act_file: str
    benchmark_file: str
    match_type: str  # "exact", "fuzzy", "partial", "none"
    similarity_score: float
    structure_match: bool
    content_match: bool
    details: Dict[str, Any]

class TableEvaluator:
    """Đánh giá độ khớp giữa các file JSON table"""
    
    def __init__(self, act_dir: str, benchmark_dir: str):
        self.act_dir = act_dir
        self.benchmark_dir = benchmark_dir
    
    def normalize_text(self, text: str) -> str:
        """Chuẩn hóa text để so sánh"""
        if not text:
            return ""
        # Loại bỏ dấu câu và khoảng trắng thừa
        text = re.sub(r'[^\w\s]', '', str(text))
        text = re.sub(r'\s+', ' ', text)
        return text.strip().lower()
    
    def add_spaces_to_vietnamese(self, text: str) -> str:
        """Thêm dấu cách vào text tiếng Việt bị dính"""
        # Danh sách các từ tiếng Việt phổ biến trong table
        vietnamese_words = [
            'actors', 'description', 'administrator', 'ca', 'sử', 'dụng', 'miêu', 'tả',
            'cách', 'một', 'admin', 'sửa', 'thông', 'tin', 'của', 'film', 'movie',
            'user', 'người', 'dùng', 'system', 'hệ', 'thống', 'database', 'cơ', 'sở',
            'dữ', 'liệu', 'table', 'bảng', 'row', 'cột', 'column', 'data', 'dữ', 'liệu',
            'id', 'name', 'tên', 'type', 'loại', 'status', 'trạng', 'thái', 'value', 'giá', 'trị',
            'date', 'ngày', 'time', 'thời', 'gian', 'created', 'tạo', 'updated', 'cập', 'nhật',
            'deleted', 'xóa', 'active', 'hoạt', 'động', 'inactive', 'không', 'hoạt', 'động',
            'primary', 'chính', 'key', 'khóa', 'foreign', 'ngoại', 'reference', 'tham', 'chiếu',
            'index', 'chỉ', 'mục', 'unique', 'duy', 'nhất', 'null', 'rỗng', 'not', 'không',
            'default', 'mặc', 'định', 'auto', 'tự', 'động', 'increment', 'tăng', 'tự', 'động',
            'varchar', 'text', 'int', 'integer', 'float', 'double', 'decimal', 'boolean', 'bool',
            'timestamp', 'datetime', 'date', 'time', 'year', 'month', 'day', 'hour', 'minute',
            'second', 'microsecond', 'enum', 'set', 'json', 'blob', 'binary', 'char', 'nchar',
            'nvarchar', 'ntext', 'image', 'xml', 'geometry', 'point', 'line', 'polygon',
            'insert', 'thêm', 'update', 'cập', 'nhật', 'delete', 'xóa', 'select', 'chọn',
            'from', 'từ', 'where', 'điều', 'kiện', 'order', 'by', 'sắp', 'xếp', 'group',
            'nhóm', 'having', 'having', 'join', 'kết', 'nối', 'inner', 'ngoại', 'left', 'trái',
            'right', 'phải', 'full', 'outer', 'cross', 'union', 'hợp', 'intersect', 'giao',
            'except', 'trừ', 'distinct', 'khác', 'biệt', 'all', 'tất', 'cả', 'any', 'bất', 'kỳ',
            'some', 'một', 'số', 'exists', 'tồn', 'tại', 'not', 'exists', 'không', 'tồn', 'tại',
            'between', 'giữa', 'in', 'trong', 'like', 'giống', 'is', 'null', 'là', 'rỗng',
            'is', 'not', 'null', 'không', 'là', 'rỗng', 'and', 'và', 'or', 'hoặc', 'xor', 'hoặc', 'loại', 'trừ'
        ]
        
        # Sắp xếp theo độ dài giảm dần để ưu tiên từ dài hơn
        vietnamese_words.sort(key=len, reverse=True)
        
        result = text
        for word in vietnamese_words:
            # Tìm pattern như "tảcách" và thay bằng "tả cách"
            pattern = f'({word})(?=[a-zàáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ])'
            result = re.sub(pattern, r'\1 ', result, flags=re.IGNORECASE)
        
        # Làm sạch khoảng trắng thừa
        result = re.sub(r'\s+', ' ', result).strip()
        
        return result
    
    def normalize_for_comparison(self, text: str) -> str:
        """Chuẩn hóa text để so sánh - thêm dấu cách vào từ bị dính"""
        if not text:
            return ""
        # 1. Thêm dấu cách vào text tiếng Việt bị dính
        spaced_text = self.add_spaces_to_vietnamese(str(text))
        
        # 2. Chuẩn hóa cơ bản (loại bỏ dấu câu, khoảng trắng thừa)
        normalized = self.normalize_text(spaced_text)
        
        return normalized
    
    def compare_table_structures(self, act_data: Dict, benchmark_data: Dict) -> Dict[str, Any]:
        """So sánh cấu trúc của hai table"""
        structure_result = {
            "table_id_match": act_data.get("table_id") == benchmark_data.get("table_id"),
            "description_match": act_data.get("description") == benchmark_data.get("description"),
            "pages_match": act_data.get("pages") == benchmark_data.get("pages"),
            "rows_match": act_data.get("rows") == benchmark_data.get("rows"),
            "columns_match": act_data.get("columns") == benchmark_data.get("columns"),
            "data_length_match": len(act_data.get("data", [])) == len(benchmark_data.get("data", []))
        }
        
        # Tính điểm cấu trúc
        structure_score = sum(structure_result.values()) / len(structure_result)
        
        return {
            "score": structure_score,
            "details": structure_result
        }
    
    def compare_table_content(self, act_data: Dict, benchmark_data: Dict) -> Dict[str, Any]:
        """So sánh nội dung của hai table"""
        act_rows = act_data.get("data", [])
        benchmark_rows = benchmark_data.get("data", [])
        
        if not act_rows or not benchmark_rows:
            return {"score": 0.0, "matched_rows": 0, "total_rows": 0, "details": []}
        
        matched_rows = 0
        total_rows = max(len(act_rows), len(benchmark_rows))
        row_details = []
        
        for i in range(min(len(act_rows), len(benchmark_rows))):
            act_row = act_rows[i]
            benchmark_row = benchmark_rows[i]
            
            # So sánh từng cell trong row
            row_match_score = 0.0
            cell_matches = 0
            total_cells = max(len(act_row), len(benchmark_row))
            
            for key in set(act_row.keys()) | set(benchmark_row.keys()):
                act_cell = act_row.get(key, "")
                benchmark_cell = benchmark_row.get(key, "")
                
                # Chuẩn hóa text để so sánh
                act_normalized = self.normalize_for_comparison(act_cell)
                benchmark_normalized = self.normalize_for_comparison(benchmark_cell)
                
                # Tính similarity
                if act_normalized == benchmark_normalized:
                    cell_similarity = 1.0
                else:
                    cell_similarity = fuzz.ratio(act_normalized, benchmark_normalized) / 100.0
                
                if cell_similarity >= 0.8:  # Threshold cho cell match
                    cell_matches += 1
                
                row_match_score += cell_similarity
            
            if total_cells > 0:
                row_match_score /= total_cells
            
            if row_match_score >= 0.8:  # Threshold cho row match
                matched_rows += 1
            
            row_details.append({
                "row_index": i,
                "match_score": row_match_score,
                "cell_matches": cell_matches,
                "total_cells": total_cells,
                "act_row": act_row,
                "benchmark_row": benchmark_row
            })
        
        content_score = matched_rows / total_rows if total_rows > 0 else 0.0
        
        return {
            "score": content_score,
            "matched_rows": matched_rows,
            "total_rows": total_rows,
            "details": row_details
        }
    
    def evaluate_table_files(self, filename: str) -> TableMatchResult:
        """Đánh giá độ khớp giữa hai file table cụ thể"""
        act_file = os.path.join(self.act_dir, filename)
        benchmark_file = os.path.join(self.benchmark_dir, filename)
        
        if not os.path.exists(act_file):
            return TableMatchResult(
                act_file=filename,
                benchmark_file=filename,
                match_type="none",
                similarity_score=0.0,
                structure_match=False,
                content_match=False,
                details={"error": f"Act file not found: {act_file}"}
            )
        
        if not os.path.exists(benchmark_file):
            return TableMatchResult(
                act_file=filename,
                benchmark_file=filename,
                match_type="none",
                similarity_score=0.0,
                structure_match=False,
                content_match=False,
                details={"error": f"Benchmark file not found: {benchmark_file}"}
            )
        
        try:
            # Đọc và parse JSON files
            with open(act_file, 'r', encoding='utf-8') as f:
                act_data = json.load(f)
            
            with open(benchmark_file, 'r', encoding='utf-8') as f:
                benchmark_data = json.load(f)
            
            # So sánh cấu trúc
            structure_result = self.compare_table_structures(act_data, benchmark_data)
            
            # So sánh nội dung
            content_result = self.compare_table_content(act_data, benchmark_data)
            
            # Tính điểm tổng hợp
            overall_score = (structure_result["score"] * 0.3 + content_result["score"] * 0.7)
            
            # Xác định loại match
            if overall_score >= 0.95:
                match_type = "exact"
            elif overall_score >= 0.8:
                match_type = "fuzzy"
            elif overall_score >= 0.6:
                match_type = "partial"
            else:
                match_type = "none"
            
            return TableMatchResult(
                act_file=filename,
                benchmark_file=filename,
                match_type=match_type,
                similarity_score=overall_score,
                structure_match=structure_result["score"] >= 0.8,
                content_match=content_result["score"] >= 0.8,
                details={
                    "structure": structure_result,
                    "content": content_result,
                    "overall_score": overall_score
                }
            )
            
        except Exception as e:
            return TableMatchResult(
                act_file=filename,
                benchmark_file=filename,
                match_type="none",
                similarity_score=0.0,
                structure_match=False,
                content_match=False,
                details={"error": f"Error processing files: {str(e)}"}
            )
    
    def evaluate_all_tables(self) -> Dict[str, Any]:
        """Đánh giá tất cả các file table"""
        # Lấy danh sách file từ act_dir
        act_files = [f for f in os.listdir(self.act_dir) if f.endswith('.json')]
        act_files.sort()  # Sắp xếp theo tên
        
        results = {}
        total_files = len(act_files)
        exact_matches = 0
        fuzzy_matches = 0
        partial_matches = 0
        total_similarity = 0.0
        
        for filename in act_files:
            result = self.evaluate_table_files(filename)
            results[filename] = {
                "match_type": result.match_type,
                "similarity_score": result.similarity_score,
                "structure_match": result.structure_match,
                "content_match": result.content_match,
                "details": result.details
            }
            
            if result.match_type == "exact":
                exact_matches += 1
            elif result.match_type == "fuzzy":
                fuzzy_matches += 1
            elif result.match_type == "partial":
                partial_matches += 1
            
            total_similarity += result.similarity_score
        
        # Tính thống kê tổng quan
        average_similarity = total_similarity / total_files if total_files > 0 else 0.0
        match_percentage = ((exact_matches + fuzzy_matches + partial_matches) / total_files * 100) if total_files > 0 else 0.0
        exact_percentage = (exact_matches / total_files * 100) if total_files > 0 else 0.0
        
        results["summary"] = {
            "total_files_evaluated": total_files,
            "exact_matches": exact_matches,
            "fuzzy_matches": fuzzy_matches,
            "partial_matches": partial_matches,
            "no_matches": total_files - (exact_matches + fuzzy_matches + partial_matches),
            "match_percentage": round(match_percentage, 2),
            "exact_match_percentage": round(exact_percentage, 2),
            "average_similarity": round(average_similarity, 3)
        }
        
        return results

def main():
    parser = argparse.ArgumentParser(description="Đánh giá độ khớp giữa các file JSON table trong Act và Benchmark.")
    parser.add_argument("--act-dir", type=str, default="D:/extractv3/Act/table/3",
                        help="Đường dẫn đến thư mục chứa file table Act.")
    parser.add_argument("--benchmark-dir", type=str, default="D:/extractv3/benchmark/table/3",
                        help="Đường dẫn đến thư mục chứa file table Benchmark.")
    parser.add_argument("--file", type=str,
                        help="Tên file cụ thể để đánh giá (ví dụ: table_1_merged_pages1-2.json). Nếu không cung cấp, sẽ đánh giá tất cả files.")
    parser.add_argument("--output", type=str,
                        help="Đường dẫn đến file JSON để lưu kết quả.")
    parser.add_argument("--verbose", action="store_true",
                        help="Hiển thị thông tin chi tiết.")
    
    args = parser.parse_args()
    
    evaluator = TableEvaluator(args.act_dir, args.benchmark_dir)
    
    if args.file:
        # Đánh giá file cụ thể
        result = evaluator.evaluate_table_files(args.file)
        
        if "error" in result.details:
            print(f"Loi: {result.details['error']}")
            return
        
        print(f"\n=== KET QUA DANH GIA FILE {args.file} ===")
        print(f"Loai match: {result.match_type.upper()}")
        print(f"Diem tuong dong: {result.similarity_score:.3f}")
        print(f"Cau truc khop: {'Co' if result.structure_match else 'Khong'}")
        print(f"Noi dung khop: {'Co' if result.content_match else 'Khong'}")
        
        if args.verbose:
            print(f"\n=== CHI TIET CAU TRUC ===")
            structure_details = result.details.get("structure", {}).get("details", {})
            for key, value in structure_details.items():
                print(f"  {key}: {'Khop' if value else 'Khong khop'}")
            
            print(f"\n=== CHI TIET NOI DUNG ===")
            content_details = result.details.get("content", {})
            print(f"  So dong khop: {content_details.get('matched_rows', 0)}/{content_details.get('total_rows', 0)}")
            print(f"  Diem noi dung: {content_details.get('score', 0):.3f}")
            
            if args.verbose and content_details.get("details"):
                print(f"\n=== CHI TIET TUNG DONG ===")
                for i, row_detail in enumerate(content_details["details"][:5]):  # Chỉ hiển thị 5 dòng đầu
                    print(f"  Dong {row_detail['row_index']}: {row_detail['match_score']:.3f} ({row_detail['cell_matches']}/{row_detail['total_cells']} cells)")
    
    else:
        # Đánh giá tất cả files
        results = evaluator.evaluate_all_tables()
        
        if "error" in results:
            print(f"Loi: {results['error']}")
            return
        
        print(f"\n=== KET QUA DANH GIA TONG QUAN ===")
        if "summary" in results:
            summary = results["summary"]
            print(f"Tong so files danh gia: {summary['total_files_evaluated']}")
            print(f"Phan tram khop: {summary['match_percentage']}%")
            print(f"Phan tram khop chinh xac: {summary['exact_match_percentage']}%")
            print(f"Diem tuong dong trung binh: {summary['average_similarity']}")
            print(f"Exact matches: {summary['exact_matches']}")
            print(f"Fuzzy matches: {summary['fuzzy_matches']}")
            print(f"Partial matches: {summary['partial_matches']}")
            print(f"No matches: {summary['no_matches']}")
        
        print(f"\n=== CHI TIET TUNG FILE ===")
        for filename, result in results.items():
            if filename == "summary":
                continue
            if "error" in result:
                print(f"File {filename}: LOI - {result['error']}")
            else:
                print(f"File {filename}: {result['match_type'].upper()} - {result['similarity_score']:.3f}")
    
    # Lưu kết quả nếu có output file
    if args.output:
        output_dir = os.path.dirname(args.output)
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir)
        
        if args.file:
            # Lưu kết quả cho file cụ thể
            result_data = {
                "file": args.file,
                "match_type": result.match_type,
                "similarity_score": result.similarity_score,
                "structure_match": result.structure_match,
                "content_match": result.content_match,
                "details": result.details
            }
        else:
            # Lưu kết quả cho tất cả files
            result_data = results
        
        with open(args.output, 'w', encoding='utf-8') as f:
            json.dump(result_data, f, ensure_ascii=False, indent=2)
        print(f"\nKet qua da duoc luu vao: {args.output}")

if __name__ == "__main__":
    main()


"""
python evaluate/table.py --file table_1_merged_pages1-2.json --verbose
python evaluate/table.py
python evaluate/table.py --output results.json
python evaluate/table.py --act-dir Act/table --benchmark-dir benchmark/table

python evaluate/table.py --act-dir "D:\extractv3\Act\docling\table\2" --benchmark-dir "D:\extractv3\benchmark\table\2" --output results2.json      
python evaluate/table.py --act-dir "D:\extractv3\Act\table\2" --benchmark-dir "D:\extractv3\benchmark\table\2" --output results2.json

python evaluate/table.py --act-dir "D:\extractv3\Act\table\1" --benchmark-dir "D:\extractv3\benchmark\table\1" --output results1.json

"""
