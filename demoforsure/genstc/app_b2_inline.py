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
            rel = _coerce_storage_key(ap)  # xác nhận phải bắt đầu 'uploads/' & không có '..'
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


@app.post("/tables-json")
async def tables_json(req: ProcessReq):
    pdf_path = resolve_pdf_path(req.storage_key, req.abs_path)

    def run_pipeline_tables_only(pdf_path: Path, working_dir: Path) -> Dict[str, Any]:
        # === Import y hệt /process ===
        from heading_txt_extractor import OptimizedTOCExtractor
        from heading_json_extractor import HeadingSectionFinder
        from selected_heading_extractor import UseCaseHeadingSelector
        from pdf_section_cutter import SectionCutter
        from UC_table import PDFTableMerger

        # 1) TOC (đúng tên hàm của pipeline cũ)
        extractor = OptimizedTOCExtractor(debug=False)
        toc_items = extractor.extract_from_path(str(pdf_path))

        # 2) Heading JSON (truyền toc_items như /process)
        finder = HeadingSectionFinder(debug=False)
        headings = finder.extract_from_path(str(pdf_path), toc_items)

        # 3) Chọn heading cần cắt (dùng đúng API của pipeline cũ)
        selector = UseCaseHeadingSelector()
        selected = selector.select_from_list(headings)

        # Chuẩn hoá sections_data giống /process để SectionCutter nhận đúng định dạng
        if isinstance(selected, dict):
            sections_data = [selected]
        elif isinstance(selected, list):
            sections_data = selected
        else:
            # có repo trả về chuỗi JSON
            sections_data = json.loads(selected)
            if isinstance(sections_data, dict) and "sections" in sections_data:
                sections_data = sections_data["sections"]

        # 4) Cắt section ra thư mục tạm (API & origin_mode y như /process)
        out_sections_dir = Path(working_dir) / "selected_pdf"
        out_sections_dir.mkdir(parents=True, exist_ok=True)

        cutter = SectionCutter.from_list(
            pdf_path=str(pdf_path),
            sections_data=sections_data,
            out_dir=str(out_sections_dir),
            origin_mode="top",
        )
        try:
            cutter.cut_all()
        finally:
            # một số impl có tài nguyên cần đóng
            try:
                cutter.close()
            except Exception:
                pass

        # 5) Duyệt tất cả section → trích bảng → gom JSON (KHÔNG gọi LLM)
        section_files = sorted(out_sections_dir.glob("*.pdf"))
        all_tables: list = []
        for sf in section_files:
            out_tables_dir = Path(working_dir) / "UC_table" / sf.stem
            out_tables_dir.mkdir(parents=True, exist_ok=True)

            merger = PDFTableMerger(pdf_path=str(sf), output_dir=str(out_tables_dir))
            tables = merger.detect_tables_with_positions()
            groups = merger.group_tables(tables)

            # export_to_json: có repo trả list hoặc dict {"tables":[...]}
            tables_json = merger.export_to_json(groups, save_files=False)
            if isinstance(tables_json, dict) and "tables" in tables_json:
                all_tables.extend(tables_json["tables"])
            elif isinstance(tables_json, list):
                all_tables.extend(tables_json)
            elif tables_json:
                all_tables.append(tables_json)

        return {"tables": all_tables}

    workdir = Path(tempfile.mkdtemp(prefix="tables_only_"))
    try:
        payload = run_pipeline_tables_only(pdf_path, workdir)
        return JSONResponse(payload)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Table extraction error: {type(e).__name__}: {e}"
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@app.post("/gen_scenario")
async def gen_scenario(req: ProcessReq):
    pdf_path = resolve_pdf_path(req.storage_key, req.abs_path)

    def run_pipeline_and_llm(pdf_path: Path, working_dir: Path) -> Dict[str, Any]:
        # ====== import modules của bạn ngay trong hàm ======
        from heading_txt_extractor import OptimizedTOCExtractor
        from heading_json_extractor import HeadingSectionFinder
        from selected_heading_extractor import UseCaseHeadingSelector
        from pdf_section_cutter import SectionCutter
        from UC_table import PDFTableMerger
        from prompt_json import LLMTestCaseBatch
        from prompt_scenario import LLMScenarioBatch

        t0 = time.time()

        # 1) TOC
        extractor = OptimizedTOCExtractor(debug=False)
        toc_items = extractor.extract_from_path(str(pdf_path))

        # 2) Headings
        finder = HeadingSectionFinder(debug=False)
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

        file_idx = 1
        for sf in section_files:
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

            if (
                isinstance(tables_json, dict)
                and "tables" in tables_json
                and isinstance(tables_json["tables"], list)
            ):
                for tbl in tables_json["tables"]:
                    _dump_one(tbl, file_idx)
                    file_idx += 1
            elif isinstance(tables_json, list):
                for tbl in tables_json:
                    _dump_one(tbl, file_idx)
                    file_idx += 1
            else:
                _dump_one(tables_json, file_idx)
                file_idx += 1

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

        runner = LLMScenarioBatch(model=os.getenv("LLM_MODEL", "deepseek-chat"))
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

        runner = LLMTestCaseBatch(model=os.getenv("LLM_MODEL", "deepseek-chat"))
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
