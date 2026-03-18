# app_b2_inline.py
# POST /process -> chạy pipeline (TOC -> Heading -> Select UC -> Cut -> Merge tables)
# -> tạo các table_XXX.json -> gọi LLMTestCaseBatch -> trả về JSON từ merged_test_cases.json
#
# Cập nhật: GHÉP resolver đầu vào để nhận storage_key kiểu "uploads/..." mà KHÔNG cần ENV.
# Tự dò project_root bằng cách leo cha từ __file__ cho đến khi thấy thư mục 'uploads/'.
# Bắt buộc mọi đường dẫn cuối cùng phải nằm trong <project_root>/uploads để an toàn.

from typing import List, Optional, Dict, Any
import os, json, time, tempfile, shutil
from pathlib import Path
from typing import Optional, Dict, Any
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, model_validator
from fastapi.middleware.cors import CORSMiddleware
from functools import lru_cache


app = FastAPI(title="Backend2 (inline + LLM) — SRS PDF → Scenarios JSON")

ALLOWED_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=False,
)

# ---------------- Path helpers & root discovery ----------------


def _normalize_path_str(p: str) -> str:
    return (p or "").replace("\\", "/").strip()


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except Exception:
        return False


def _coerce_storage_key(key: str) -> str:
    """Normalise storage_key to a safe relative path beginning with 'uploads/'.
    Accepts variants like '/uploads/...', './uploads/...', 'uploads/...'.
    Forbids any '..' traversal.
    """
    s = (key or "").replace("\\", "/").strip()
    # strip leading './' repeatedly
    while s.startswith("./"):
        s = s[2:]
    # strip all leading slashes to force relative
    s = s.lstrip("/")
    if not s.startswith("uploads/"):
        raise HTTPException(400, f"storage_key must start with 'uploads/': {key}")
    if ".." in s.split("/"):
        raise HTTPException(400, "storage_key must not contain '..' segments")
    return s


@lru_cache(maxsize=1)
def find_project_root(start: Optional[Path] = None) -> Path:
    """Đi ngược từ __file__ (hoặc start) lên cho đến khi gặp thư mục có 'uploads/'."""
    here = (start or Path(__file__)).resolve()
    for p in [here] + list(here.parents):
        if (p / "uploads").is_dir():
            return p
    raise FileNotFoundError(
        "Không tìm thấy 'uploads/' ở các thư mục cha. Kiểm tra lại cấu trúc project."
    )


def resolve_pdf_path(storage_key: Optional[str], abs_path: Optional[str]) -> Path:
    project_root = (find_project_root()).resolve()
    uploads_root = (project_root / "uploads").resolve()

    key_raw = storage_key or ""
    ap = _normalize_path_str(abs_path or "")

    if key_raw:
        rel = _coerce_storage_key(key_raw)
        # Always anchor under uploads_root to avoid any traversal up to src/... even if rel contains oddities
        # rel starts with 'uploads/', so drop that prefix when joining under uploads_root
        suffix = rel.split("/", 1)[1] if "/" in rel else ""
        candidate = (uploads_root / suffix).resolve()
    elif ap:
        p = Path(ap)
        if p.is_absolute():
            candidate = p.resolve()
        else:
            # abs_path được gửi dạng 'uploads/...': xử như storage_key để không cần sửa FE
            rel = _coerce_storage_key(
                ap
            )  # xác nhận phải bắt đầu 'uploads/' & không có '..'
            suffix = rel.split("/", 1)[1] if "/" in rel else ""
            candidate = (uploads_root / suffix).resolve()
    else:
        raise HTTPException(400, "Provide storage_key or abs_path")

    # Debug (optional):
    print("[debug] __file__     =", Path(__file__).resolve())
    print("[debug] project_root =", project_root)
    print("[debug] uploads_root =", uploads_root)
    print("[debug] candidate    =", candidate)

    # Enforce uploads sandbox
    if not _is_relative_to(candidate, uploads_root):
        raise HTTPException(403, f"Đường dẫn nằm ngoài uploads/: {candidate}")

    if candidate.suffix.lower() != ".pdf":
        raise HTTPException(400, f"Only .pdf accepted: {candidate}")
    if not candidate.exists() or not candidate.is_file():
        raise HTTPException(404, f"File not found: {candidate}")

    return candidate


# ---------------- Request/Response models ----------------


class ProcessReq(BaseModel):
    storage_key: Optional[str] = None
    abs_path: Optional[str] = None

    @model_validator(mode="after")
    def _must_have_source(self) -> "ProcessReq":
        if not self.storage_key and not self.abs_path:
            raise ValueError("Provide storage_key or abs_path")
        return self


# @app.post("/tables-json")
# async def tables_json(req: ProcessReq):
#     pdf_path = resolve_pdf_path(req.storage_key, req.abs_path)

#     def run_pipeline_tables_only(pdf_path: Path, working_dir: Path) -> Dict[str, Any]:
#         # === Import y hệt /process ===
#         from heading_txt_extractor import OptimizedTOCExtractor
#         from heading_json_extractor import HeadingSectionFinder
#         from selected_heading_extractor import UseCaseHeadingSelector
#         from pdf_section_cutter import SectionCutter
#         from UC_table import PDFTableMerger

#         # 1) TOC (đúng tên hàm của pipeline cũ)
#         extractor = OptimizedTOCExtractor(debug=False)
#         toc_items = extractor.extract_from_path(str(pdf_path))

#         # 2) Heading JSON (truyền toc_items như /process)
#         finder = HeadingSectionFinder(debug=False)
#         headings = finder.extract_from_path(str(pdf_path), toc_items)

#         # 3) Chọn heading cần cắt (dùng đúng API của pipeline cũ)
#         selector = UseCaseHeadingSelector()
#         selected = selector.select_from_list(headings)

#         # Chuẩn hoá sections_data giống /process để SectionCutter nhận đúng định dạng
#         if isinstance(selected, dict):
#             sections_data = [selected]
#         elif isinstance(selected, list):
#             sections_data = selected
#         else:
#             # có repo trả về chuỗi JSON
#             sections_data = json.loads(selected)
#             if isinstance(sections_data, dict) and "sections" in sections_data:
#                 sections_data = sections_data["sections"]

#         # 4) Cắt section ra thư mục tạm (API & origin_mode y như /process)
#         out_sections_dir = Path(working_dir) / "selected_pdf"
#         out_sections_dir.mkdir(parents=True, exist_ok=True)

#         cutter = SectionCutter.from_list(
#             pdf_path=str(pdf_path),
#             sections_data=sections_data,
#             out_dir=str(out_sections_dir),
#             origin_mode="top",
#         )
#         # Log page_start và page_end cho mỗi section
#         print("\n[SectionCutter] Thông tin các section:")
#         for idx, section in enumerate(cutter.sections, 1):
#             print(f"  Section {idx}: {section.display_name}")
#             print(f"    - page_start: {section.page_start}")
#             print(f"    - page_end: {section.page_end}")
#         print()
#         #########################################################

#         try:
#             cutter.cut_all()
#         finally:
#             # một số impl có tài nguyên cần đóng
#             try:
#                 cutter.close()
#             except Exception:
#                 pass

#         # 5) Duyệt tất cả section → trích bảng → gom JSON (KHÔNG gọi LLM)
#         section_files = sorted(out_sections_dir.glob("*.pdf"))
#         all_tables: list = []
#         for sf in section_files:
#             out_tables_dir = Path(working_dir) / "UC_table" / sf.stem
#             out_tables_dir.mkdir(parents=True, exist_ok=True)

#             merger = PDFTableMerger(pdf_path=str(sf), output_dir=str(out_tables_dir))
#             tables = merger.detect_tables_with_positions()
#             groups = merger.group_tables(tables)

#             # export_to_json: có repo trả list hoặc dict {"tables":[...]}
#             tables_json = merger.export_to_json(groups, save_files=False)
#             if isinstance(tables_json, dict) and "tables" in tables_json:
#                 all_tables.extend(tables_json["tables"])
#             elif isinstance(tables_json, list):
#                 all_tables.extend(tables_json)
#             elif tables_json:
#                 all_tables.append(tables_json)

#         return {"tables": all_tables}

#     workdir = Path(tempfile.mkdtemp(prefix="tables_only_"))
#     try:
#         payload = run_pipeline_tables_only(pdf_path, workdir)
#         return JSONResponse(payload)
#     except HTTPException:
#         raise
#     except Exception as e:
#         raise HTTPException(
#             status_code=500, detail=f"Table extraction error: {type(e).__name__}: {e}"
#         )
#     finally:
#         shutil.rmtree(workdir, ignore_errors=True)


@app.post("/gen_scenario")
async def gen_scenario(req: ProcessReq):
    pdf_path = resolve_pdf_path(req.storage_key, req.abs_path)

    def run_pipeline_and_llm(pdf_path: Path, working_dir: Path) -> Dict[str, Any]:
        # ====== import modules của bạn ngay trong hàm ======
        from heading_txt_extractor_merge import OptimizedTOCExtractor
        from heading_finder_merged import HeadingSectionFinder
        from selected_heading_extractor import UseCaseHeadingSelector
        from pdf_section_cutter import SectionCutter
        from UC_table import PDFTableMerger
        from prompt_scenario import LLMScenarioBatch

        t0 = time.time()

        # 1) TOC
        extractor = OptimizedTOCExtractor(debug=False)
        toc_items = extractor.extract_from_path(str(pdf_path))

        # 2) Headings
        # finder = HeadingSectionFinder(debug=False)
        # headings = finder.extract_from_path(str(pdf_path), toc_items)
        finder = HeadingSectionFinder(debug=False)
        # toc_items: list các dòng TOC (string) hoặc list dict như hiện tại bạn đang dùng
        headings = finder.extract_from_path(str(pdf_path), toc_items)

        # 3) Chọn heading Use Case
        selector = UseCaseHeadingSelector()
        selected = selector.select_from_list(headings)

        # Chuẩn hoá selected -> list[dict]
        if isinstance(selected, dict):
            sections_data = [selected]
        elif isinstance(selected, list):
            sections_data = selected
        else:
            sections_data = json.loads(selected)
            if isinstance(sections_data, dict) and "sections" in sections_data:
                sections_data = sections_data["sections"]

        # 4) Cắt section vào thư mục tạm
        out_sections_dir = Path(working_dir) / "selected_pdf"
        out_sections_dir.mkdir(parents=True, exist_ok=True)
        cutter = SectionCutter.from_list(
            pdf_path=str(pdf_path),
            sections_data=sections_data,
            out_dir=str(out_sections_dir),
            origin_mode="top",
        )

        # Log page_start và page_end cho mỗi section
        print("\n[SectionCutter] Thông tin các section:")
        for idx, section in enumerate(cutter.sections, 1):
            print(f"  Section {idx}: {section.display_name}")
            print(f"    - page_start: {section.page_start}")
            print(f"    - page_end: {section.page_end}")
        print()
        #########################################################

        # Lưu sections trước khi close để dùng sau
        sections_list = list(cutter.sections)

        try:
            cutter.cut_all()
        finally:
            cutter.close()

        # 5) Duyệt TẤT CẢ section -> trích bảng -> đổ về usecase_json/
        section_files = sorted(out_sections_dir.glob("*.pdf"))
        if not section_files:
            return {"test_cases": []}

        dir_usecase = Path(working_dir) / "usecase_json"
        dir_usecase.mkdir(parents=True, exist_ok=True)

        # Map giữa JSON file index và section.page_start để điều chỉnh page trong caption_bbox
        json_index_to_page_start: Dict[int, int] = {}

        # Tạo map giữa section file và section tương ứng từ sections_list
        section_file_to_section: Dict[str, Any] = {}
        for idx, section in enumerate(sections_list):
            # Tìm section file tương ứng (dựa vào thứ tự)
            if idx < len(section_files):
                section_file_to_section[section_files[idx].stem] = section

        file_idx = 1
        first_json_file_path = None
        for sf in section_files:
            out_tables_dir = Path(working_dir) / "UC_table" / sf.stem
            out_tables_dir.mkdir(parents=True, exist_ok=True)

            # Lấy section tương ứng với file này
            section = section_file_to_section.get(sf.stem)
            section_page_start = section.page_start if section else 1
            out_tables_dir = Path(working_dir) / "UC_table" / sf.stem
            out_tables_dir.mkdir(parents=True, exist_ok=True)

            merger = PDFTableMerger(pdf_path=str(sf), output_dir=str(out_tables_dir))
            tables = merger.detect_tables_with_positions()
            groups = merger.group_tables(tables)
            tables_json = merger.export_to_json(groups, save_files=True)

            def _dump_one(obj: dict, idx: int):
                p = dir_usecase / f"table_{idx:03d}.json"
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(obj, f, ensure_ascii=False, indent=2)
                return p

            if (
                isinstance(tables_json, dict)
                and "tables" in tables_json
                and isinstance(tables_json["tables"], list)
            ):
                for tbl in tables_json["tables"]:
                    saved_path = _dump_one(tbl, file_idx)
                    # Lưu mapping: JSON file index -> section.page_start
                    json_index_to_page_start[file_idx] = section_page_start
                    if first_json_file_path is None:
                        first_json_file_path = saved_path
                    file_idx += 1
            elif isinstance(tables_json, list):
                for tbl in tables_json:
                    saved_path = _dump_one(tbl, file_idx)
                    # Lưu mapping: JSON file index -> section.page_start
                    json_index_to_page_start[file_idx] = section_page_start
                    if first_json_file_path is None:
                        first_json_file_path = saved_path
                    file_idx += 1
            else:
                saved_path = _dump_one(tables_json, file_idx)
                # Lưu mapping: JSON file index -> section.page_start
                json_index_to_page_start[file_idx] = section_page_start
                if first_json_file_path is None:
                    first_json_file_path = saved_path
                file_idx += 1

        # Log nội dung file JSON đầu tiên
        if first_json_file_path and first_json_file_path.exists():
            print(
                f"\n[Table Extraction] Nội dung file JSON đầu tiên: {first_json_file_path.name}"
            )
            print("=" * 80)
            try:
                with open(first_json_file_path, "r", encoding="utf-8") as f:
                    first_json_content = json.load(f)
                print(json.dumps(first_json_content, ensure_ascii=False, indent=2))
            except Exception as e:
                print(f"[ERROR] Không thể đọc file JSON: {e}")
            print("=" * 80)
            print()

        # Log nội dung file JSON thứ 2
        json_files_list = sorted(dir_usecase.glob("*.json"))
        if len(json_files_list) >= 2:
            second_json_file_path = json_files_list[1]  # Index 1 là file thứ 2
            if second_json_file_path.exists():
                print(
                    f"\n[Table Extraction] Nội dung file JSON thứ 2: {second_json_file_path.name}"
                )
                print("=" * 80)
                try:
                    with open(second_json_file_path, "r", encoding="utf-8") as f:
                        second_json_content = json.load(f)
                    print(json.dumps(second_json_content, ensure_ascii=False, indent=2))
                except Exception as e:
                    print(f"[ERROR] Không thể đọc file JSON thứ 2: {e}")
                print("=" * 80)
                print()

        # 5.5) Điều chỉnh caption_bbox của file JSON đầu tiên
        # So sánh page đầu tiên của SectionCutter với page tương ứng trong PDF gốc
        # để tính offset và cộng vào top/bottom của caption_bbox
        if first_json_file_path and first_json_file_path.exists() and sections_list:
            try:
                import pdfplumber

                # Lấy section đầu tiên
                first_section = sections_list[0]
                section_page_start = first_section.page_start

                # Lấy file PDF section đã cắt (section đầu tiên)
                if section_files:
                    first_section_pdf_path = section_files[0]

                    # Mở PDF gốc và lấy page đầu tiên của section
                    try:
                        with pdfplumber.open(str(pdf_path)) as orig_pdf:
                            if section_page_start <= len(orig_pdf.pages):
                                orig_page = orig_pdf.pages[section_page_start - 1]
                                orig_page_height = orig_page.height

                                # Mở PDF section đã cắt và lấy page đầu tiên
                                try:
                                    with pdfplumber.open(
                                        str(first_section_pdf_path)
                                    ) as cut_pdf:
                                        if len(cut_pdf.pages) > 0:
                                            cut_page = cut_pdf.pages[0]
                                            cut_page_height = cut_page.height

                                            # Tính offset: phần bị cắt ở trên
                                            # Nếu có y_boundary_start, dùng nó; nếu không, tính từ chiều cao
                                            if (
                                                first_section.y_boundary_start
                                                is not None
                                            ):
                                                # y_boundary_start là tọa độ trong PDF gốc (origin_mode="top")
                                                # Cần convert sang hệ tọa độ pdfplumber (gốc ở dưới)
                                                offset = float(
                                                    first_section.y_boundary_start
                                                )
                                                print(
                                                    f"[Caption BBox] Offset từ y_boundary_start: {offset}"
                                                )
                                            else:
                                                # Tính offset từ sự chênh lệch chiều cao
                                                offset = (
                                                    orig_page_height - cut_page_height
                                                )
                                                print(
                                                    f"[Caption BBox] Offset từ chiều cao: {orig_page_height} - {cut_page_height} = {offset}"
                                                )

                                            # Đọc file JSON đầu tiên và cập nhật caption_bbox
                                            with open(
                                                first_json_file_path,
                                                "r",
                                                encoding="utf-8",
                                            ) as f:
                                                first_json_data = json.load(f)

                                            # Lấy caption và caption_bbox từ file JSON đầu tiên
                                            first_caption = first_json_data.get(
                                                "caption", ""
                                            )
                                            caption_bbox = first_json_data.get(
                                                "caption_bbox"
                                            )

                                            if caption_bbox and isinstance(
                                                caption_bbox, dict
                                            ):
                                                # Kiểm tra điều kiện: chỉ điều chỉnh nếu page == 1
                                                caption_page = caption_bbox.get("page")
                                                if caption_page != 1:
                                                    print(
                                                        f"[Caption BBox] Bỏ qua điều chỉnh vì caption_bbox có page={caption_page} (chỉ điều chỉnh khi page=1)"
                                                    )
                                                else:
                                                    # Tạo bản copy để cập nhật
                                                    updated_bbox = caption_bbox.copy()

                                                    # Cộng offset vào top và bottom
                                                    if "top" in updated_bbox:
                                                        original_top = updated_bbox.get(
                                                            "top", 0.0
                                                        )
                                                        updated_bbox["top"] = (
                                                            float(original_top) + offset
                                                        )
                                                        print(
                                                            f"[Caption BBox] Cập nhật top: {original_top} -> {updated_bbox['top']}"
                                                        )

                                                    if "bottom" in updated_bbox:
                                                        original_bottom = (
                                                            updated_bbox.get(
                                                                "bottom", 0.0
                                                            )
                                                        )
                                                        updated_bbox["bottom"] = (
                                                            float(original_bottom)
                                                            + offset
                                                        )
                                                        print(
                                                            f"[Caption BBox] Cập nhật bottom: {original_bottom} -> {updated_bbox['bottom']}"
                                                        )

                                                    # Cập nhật lại file JSON đầu tiên với caption_bbox đã điều chỉnh
                                                    first_json_data["caption_bbox"] = (
                                                        updated_bbox
                                                    )
                                                    with open(
                                                        first_json_file_path,
                                                        "w",
                                                        encoding="utf-8",
                                                    ) as f:
                                                        json.dump(
                                                            first_json_data,
                                                            f,
                                                            ensure_ascii=False,
                                                            indent=2,
                                                        )
                                                    print(
                                                        f"[Caption BBox] Đã điều chỉnh và cập nhật caption_bbox cho file JSON đầu tiên (caption: '{first_caption}')"
                                                    )
                                            else:
                                                print(
                                                    f"[Caption BBox] Không tìm thấy caption_bbox trong file JSON đầu tiên để điều chỉnh"
                                                )
                                        else:
                                            print(
                                                f"[Caption BBox] PDF section đã cắt không có page nào"
                                            )
                                except Exception as e:
                                    print(
                                        f"[Caption BBox] Không thể mở PDF section đã cắt: {first_section_pdf_path}, lỗi: {e}"
                                    )
                            else:
                                print(
                                    f"[Caption BBox] Page {section_page_start} không tồn tại trong PDF gốc"
                                )
                    except Exception as e:
                        print(
                            f"[Caption BBox] Không thể mở PDF gốc: {pdf_path}, lỗi: {e}"
                        )
                else:
                    print(f"[Caption BBox] Không tìm thấy file PDF section đầu tiên")
            except Exception as e:
                print(
                    f"[ERROR] Lỗi khi điều chỉnh caption_bbox cho file JSON đầu tiên: {e}"
                )
                import traceback

                traceback.print_exc()

        # 5.6) Trích xuất và lưu caption_bbox từ tất cả JSON files trước khi gửi LLM
        # Mapping: caption -> caption_bbox để sau này chèn lại vào kết quả
        caption_bbox_map: Dict[str, Optional[Dict[str, Any]]] = {}
        json_files_list = sorted(dir_usecase.glob("*.json"))

        for json_file in json_files_list:
            try:
                with open(json_file, "r", encoding="utf-8") as f:
                    json_data = json.load(f)

                # Lấy caption và caption_bbox từ JSON
                caption = json_data.get("caption", "")
                caption_bbox = json_data.get("caption_bbox")

                # Lấy index từ tên file (table_001.json -> 1)
                try:
                    # Extract số từ tên file: table_001.json -> 1
                    file_stem = json_file.stem  # "table_001"
                    file_index = int(file_stem.split("_")[-1])  # "001" -> 1
                    section_page_start = json_index_to_page_start.get(file_index, 1)
                except (ValueError, IndexError):
                    # Nếu không parse được, dùng giá trị mặc định
                    section_page_start = 1
                    print(
                        f"[Caption BBox] Không thể lấy index từ tên file: {json_file.name}, dùng page_start mặc định: 1"
                    )

                # Điều chỉnh giá trị page trong caption_bbox: page = page + section.page_start - 1
                if (
                    caption_bbox
                    and isinstance(caption_bbox, dict)
                    and "page" in caption_bbox
                ):
                    # Tạo bản copy để không ảnh hưởng đến dữ liệu gốc
                    adjusted_bbox = caption_bbox.copy()
                    original_page = adjusted_bbox.get("page")
                    if isinstance(original_page, (int, float)):
                        # Công thức: new_page = original_page + section.page_start - 1
                        adjusted_page = int(original_page) + section_page_start - 1
                        # Đảm bảo page không âm
                        adjusted_page = max(1, adjusted_page)
                        adjusted_bbox["page"] = adjusted_page
                        print(
                            f"[Caption BBox] Điều chỉnh page từ {original_page} -> {adjusted_page} (page_start={section_page_start}) cho caption: '{caption}'"
                        )
                        caption_bbox = adjusted_bbox

                # Lưu vào map (dùng caption làm key để match với UC_id sau này)
                if caption:
                    caption_bbox_map[caption] = caption_bbox
                    print(
                        f"[Caption BBox] Đã lưu caption_bbox cho caption: '{caption}'"
                    )

                # Xóa caption_bbox khỏi JSON trước khi gửi LLM
                if "caption_bbox" in json_data:
                    del json_data["caption_bbox"]
                    # Ghi lại file JSON đã xóa caption_bbox
                    with open(json_file, "w", encoding="utf-8") as f:
                        json.dump(json_data, f, ensure_ascii=False, indent=2)
                    print(
                        f"[Caption BBox] Đã xóa caption_bbox khỏi file: {json_file.name}"
                    )
            except Exception as e:
                print(f"[ERROR] Lỗi xử lý file {json_file.name}: {e}")

        # 6) Gọi LLM để sinh và GỘP thành 1 file JSON duy nhất
        # PROMPT_FILE mặc định: cùng thư mục với file này -> prompt.txt
        prompt_file = Path(
            os.getenv(
                "PROMPT_FILE",
                Path(__file__).resolve().parent / "prompt_sce.txt",
            )
        )
        out_scn_dir = Path(working_dir) / "scenario"
        out_scn_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_scn_dir / "merged_scenarios.json"

        runner = LLMScenarioBatch(
            model=os.getenv("LLM_MODEL", "gpt-4.1")
        )
        runner.run(
            prompt_file=str(prompt_file),
            json_dir=str(dir_usecase),
            out_path=str(out_path),
            renumber=True,
            start_index=1,
            id_width=3,
            id_prefix="S_",
        )

        if not out_path.exists():
            raise HTTPException(500, "LLM output not found")
        try:
            merged_data = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception as e:
            raise HTTPException(500, f"Invalid merged JSON: {e}")

        # 6.5) Chèn lại caption_bbox vào kết quả từ LLM
        # Match UC_id trong scenarios với caption trong map
        if "scenarios" in merged_data and isinstance(merged_data["scenarios"], list):
            for scenario in merged_data["scenarios"]:
                if isinstance(scenario, dict):
                    uc_id = scenario.get("UC_id", "")
                    # Tìm caption_bbox tương ứng với UC_id
                    if uc_id in caption_bbox_map:
                        scenario["caption_bbox"] = caption_bbox_map[uc_id]
                        print(
                            f"[Caption BBox] Đã chèn caption_bbox cho UC_id: '{uc_id}'"
                        )
                    else:
                        # Thử match một phần nếu không khớp chính xác
                        matched = False
                        for caption_key, bbox_value in caption_bbox_map.items():
                            if caption_key and (
                                caption_key in uc_id or uc_id in caption_key
                            ):
                                scenario["caption_bbox"] = bbox_value
                                print(
                                    f"[Caption BBox] Đã chèn caption_bbox (partial match) cho UC_id: '{uc_id}' với caption: '{caption_key}'"
                                )
                                matched = True
                                break
                        if not matched:
                            scenario["caption_bbox"] = None
                            print(
                                f"[Caption BBox] Không tìm thấy caption_bbox cho UC_id: '{uc_id}'"
                            )

        return merged_data

    workdir = Path(tempfile.mkdtemp(prefix="b2_inline_llm_"))
    try:
        merged_json = run_pipeline_and_llm(pdf_path, workdir)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Processing error: {type(e).__name__}: {e}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    return JSONResponse(merged_json)


class GenTCReq(BaseModel):
    prompt_path: str
    # NHẬN THÊM objects (list[dict]) – tuỳ chọn
    objects: Optional[List[Dict[str, Any]]] = None
    # BACKWARD-COMPAT: vẫn cho phép chạy theo thư mục như cũ
    json_dir: Optional[str] = None
    out_path: Optional[str] = "merged_test_cases.json"

    # Giữ nguyên các tham số cũ
    renumber: bool = False
    start_index: int = 1
    id_width: int = 3
    id_prefix: str = "S_"


@app.post("/gen_scenario/gentc")
async def gen_tc(request: Request):
    from prompt_json import LLMTestCaseBatch

    # 0) Đọc raw JSON: chấp nhận dict hoặc list[dict]
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Body must be valid JSON")

    if isinstance(payload, dict):
        objects = [payload]  # 1 dict → bọc thành list
    elif isinstance(payload, list):
        objects = payload  # đã là list các dict
    else:
        raise HTTPException(400, "JSON must be an object or a list of objects")

    if len(objects) == 0:
        raise HTTPException(400, "Empty list")

    prompt_file = Path(
        os.getenv("PROMPT_FILE", Path(__file__).resolve().parent / "prompt_tc.txt")
    )
    if not prompt_file.exists():
        raise HTTPException(500, f"prompt file not found: {prompt_file}")
    working_dir = Path(tempfile.mkdtemp(prefix="gentc_"))
    try:
        out_scn_dir = working_dir / "scenario"
        out_scn_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_scn_dir / "merged_test_cases.json"

        runner = LLMTestCaseBatch(
            model=os.getenv("LLM_MODEL", "gpt-4.1")
        )
        merged = runner.run_for_objects(
            prompt_file=str(prompt_file),
            objects=objects,
            out_path=str(out_path),
            renumber=False,
            start_index=1,
            id_width=3,
            id_prefix="S_",
        )

        if merged is None:
            if not out_path.exists():
                raise HTTPException(500, "LLM output not found")
            try:
                merged = json.loads(out_path.read_text(encoding="utf-8"))
            except Exception as e:
                raise HTTPException(500, f"Invalid merged JSON: {e}")
        return JSONResponse(merged)

    finally:
        shutil.rmtree(working_dir, ignore_errors=True)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app_b2_inline:app", host="127.0.0.1", port=9002, reload=True)
