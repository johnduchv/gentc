# batch_json_pipeline_gemini.py
import os
import re
import json
import argparse
from pathlib import Path
from typing import List, Dict, Any, Optional

from dotenv import load_dotenv
import google.generativeai as genai

load_dotenv()


class LLMTestCaseBatch:
    """
    Two-phase flow (Gemini):
      Phase 1: gửi toàn bộ CHAIN (LLM lắng nghe / không trả lời dài)
      Phase 2: lần lượt gửi NỘI DUNG JSON (text) → yêu cầu trả về JSON test_cases
    Sau cùng: gộp tất cả test_cases và hậu xử lý đánh lại S_id: S_001, S_002, ...
    """

    FINAL_PROMPT_TEMPLATE = """Hãy áp dụng tất cả các hướng dẫn trên để tạo test cases cho requirement/use case sau (dữ liệu JSON):

{file_content}

Chỉ trả về JSON **thuần** theo đúng format sau (không thêm mô tả, không markdown):

{{
  "test_cases": [
    {{
      "test_item": "Đăng nhập thành công với email và password hợp lệ",
      "test_classification": "Positive",
      "steps": [
        {{
          "step_order": 1,
          "action_description": "Mở ứng dụng",
          "input_data": {{"url": "http"}},
          "expected_output": "Màn hình giao diện chính của ứng dụng được hiển thị"
        }},
        {{
          "step_order": 2,
          "action_description": "Chọn nút 'Login' trên màn hình giao diện",
          "input_data": {{}},
          "expected_output": "Màn hình đăng nhập được hiển thị với các trường email và password"
        }},
        {{
          "step_order": 3,
          "action_description": "Nhập email hợp lệ đã đăng ký trong hệ thống",
          "input_data": {{
            "email": "user@example.com"
          }},
          "expected_output": "Email được nhập thành công vào trường email"
        }},
        {{
          "step_order": 4,
          "action_description": "Nhập mật khẩu chính xác cho tài khoản",
          "input_data": {{
            "password": "SecurePass123!"
          }},
          "expected_output": "Mật khẩu được nhập thành công (hiển thị dạng ***)"
        }},
        {{
          "step_order": 5,
          "action_description": "Ấn nút 'Log in'",
          "input_data": {{}},
          "expected_output": "Hệ thống xử lý đăng nhập và chuyển hướng đến trang Home"
        }},
      ],
    }},
  ]
}}

"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        # NOTE: dùng đúng tên model như list_models trả về (có prefix "models/")
        model: str = "models/gemini-3-flash-preview",
        temperature: float = 0.2,
        top_p: float = 0.9,
        top_k: int = 40,
        response_mime_type: str = "application/json",
    ) -> None:
        self.api_key = api_key or os.getenv("GEMINI")
        if not self.api_key:
            raise ValueError("Thiếu API key: hãy set biến môi trường GEMINI trong .env hoặc environment.")

        genai.configure(api_key=self.api_key)
        self.model_name = model
        self.temperature = temperature

        self.model = genai.GenerativeModel(
            model_name=model,
            generation_config={
                "temperature": temperature,
                "top_p": top_p,
                "top_k": top_k,
                # Ép trả JSON (giảm lỗi rò chữ ngoài JSON)
                "response_mime_type": response_mime_type,
            },
        )

    # ---------- CHAIN utils ----------
    @staticmethod
    def parse_prompt_file(prompt_file: str) -> Dict[str, str]:
        """Đọc prompt.txt và tách thành các ChainN:... giữ nguyên nội dung."""
        try:
            with open(prompt_file, "r", encoding="utf-8") as f:
                content = f.read()
            chains = {}
            matches = re.findall(
                r"(Chain\d+):\s*\n(.*?)(?=Chain\d+:|$)", content, re.DOTALL
            )
            for name, body in matches:
                chains[name] = body.strip()
            if not chains:
                print(" Không tìm thấy 'ChainN:' trong prompt file.")
            return chains
        except Exception as e:
            print(f" Lỗi đọc prompt file: {e}")
            return {}

    def send_all_chains_once(self, chains: Dict[str, str]) -> List[Dict[str, str]]:
        """
        Giữ nguyên signature + return type như file cũ: trả về messages_ctx (list[dict])
        để các hàm run/run_for_objects không phải đổi luồng.
        Với Gemini, ta sẽ gộp chain thành 1 'context' và lưu vào self.chain_context.
        """
        messages = [
            {
                "role": "system",
                "content": (
                    "Two-phase flow. Phase 1: I will send a series of instructions tagged as chains. "
                    "You should only minimally acknowledge (or remain silent). "
                    "Phase 2: I will send JSON contents; ONLY THEN you must produce the required JSON output."
                ),
            }
        ]

        ordered_keys = sorted(chains.keys())
        for chain_key in ordered_keys:
            chain_content = chains[chain_key]
            messages.append({"role": "user", "content": chain_content})

        # Lưu context cho Gemini
        self.chain_context = "\n\n".join(
            [m["content"] for m in messages if isinstance(m, dict) and "content" in m]
        )

        # (tuỳ chọn) ping nhẹ để "warm up" - không bắt buộc
        # try:
        #     _ = self.model.generate_content("OK", generation_config={"max_output_tokens": 1, "temperature": 0.0})
        # except Exception:
        #     pass

        return messages

    # ---------- Input scanning (JSON) ----------
    @staticmethod
    def scan_json_folder(json_dir: str) -> List[Path]:
        p = Path(json_dir)
        if not p.exists():
            print(f" Thư mục '{json_dir}' không tồn tại.")
            return []
        files = sorted(p.glob("*.json"))
        if not files:
            print(f" Không tìm thấy file .json trong '{json_dir}'.")
        return files

    @staticmethod
    def read_json_as_text(path: Path) -> str:
        """
        Gửi nguyên văn nội dung JSON (text) cho LLM – khớp luồng ban đầu nhưng thay CSV -> JSON.
        Nếu file có BOM/encoding lạ thì cố gắng đọc lại.
        """
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return path.read_text(encoding="utf-8-sig")
        except Exception as e:
            print(f" Lỗi đọc JSON {path.name}: {e}")
            return ""

    # ---------- LLM per-file ----------
    @staticmethod
    def _extract_first_json_block(text: str) -> Optional[str]:
        """
        Cắt khối JSON thuần từ phản hồi (phòng trường hợp model rò rỉ chữ ngoài JSON).
        Lấy khối {...} ngoài cùng đầu tiên.
        """
        start = text.find("{")
        end = text.rfind("}") + 1
        if start == -1 or end <= 0:
            return None
        return text[start:end]

    def _messages_to_prompt(self, messages: List[Dict[str, str]]) -> str:
        """
        Convert messages_ctx + final user prompt thành 1 prompt string cho Gemini.
        Giữ đúng thứ tự nội dung.
        """
        parts: List[str] = []
        for m in messages:
            if not isinstance(m, dict):
                continue
            role = (m.get("role") or "").strip()
            content = (m.get("content") or "").strip()
            if not content:
                continue
            # Prefix nhẹ để giữ ranh giới vai trò (không bắt buộc)
            if role:
                parts.append(f"[{role.upper()}]\n{content}")
            else:
                parts.append(content)
        return "\n\n".join(parts).strip()

    def ask_llm_for_one_doc(
        self, messages_ctx: List[Dict[str, str]], json_text: str
    ) -> Optional[Dict[str, Any]]:
        final_prompt = self.FINAL_PROMPT_TEMPLATE.format(file_content=json_text)
        msgs = list(messages_ctx) + [{"role": "user", "content": final_prompt}]
        prompt = self._messages_to_prompt(msgs)

        try:
            resp = self.model.generate_content(prompt)
            raw = (getattr(resp, "text", None) or "").strip()

            json_block = self._extract_first_json_block(raw)
            if not json_block:
                print(" Không tìm thấy JSON trong phản hồi.")
                return None
            return json.loads(json_block)
        except json.JSONDecodeError as e:
            print(f" JSONDecodeError: {e}")
            return None
        except Exception as e:
            print(f" Lỗi gọi LLM: {e}")
            return None

    # ---------- Post-process: renumber S_id ----------
    @staticmethod
    def _normalize_prefix(prefix: str) -> str:
        return prefix if prefix.endswith("_") else (prefix + "_")

    @classmethod
    def renumber_testcases(
        cls,
        merged: Dict[str, Any],
        start: int = 1,
        width: int = 3,
        prefix: str = "S_",
        key: str = "test_cases",
        id_field: str = "s_id",
    ) -> Dict[str, Any]:
        """
        Đánh lại S_id tuần tự: S_001, S_002, ...
        - Không phụ thuộc vào S_id cũ (ghi đè luôn theo thứ tự hiện tại).
        """
        prefix = cls._normalize_prefix(prefix)
        items = merged.get(key, [])
        if not isinstance(items, list):
            return merged

        counter = start
        for obj in items:
            if isinstance(obj, dict):
                obj[id_field] = f"{prefix}{str(counter).zfill(width)}"
                counter += 1
        return merged

    # ---------- Orchestrator ----------
    def run(
        self,
        prompt_file: str,
        json_dir: str,
        out_path: str,
        renumber: bool = True,
        start_index: int = 1,
        id_width: int = 3,
        id_prefix: str = "S_",
    ) -> None:
        # 1) Parse chains
        chains = self.parse_prompt_file(prompt_file)
        if not chains:
            return

        # 2) Phase 1: send chains (LLM lắng nghe)
        messages_ctx = self.send_all_chains_once(chains)

        # 3) Quét thư mục JSON
        json_files = self.scan_json_folder(json_dir)
        if not json_files:
            return

        # 4) Gửi lần lượt từng JSON, gộp kết quả
        merged: Dict[str, Any] = {"test_cases": []}
        total_files = 0
        total_items = 0

        for idx, path in enumerate(json_files, 1):
            print(f"\n→ [{idx}/{len(json_files)}] Gửi: {path.name}")
            doc_text = self.read_json_as_text(path)
            if not doc_text.strip():
                print("   Bỏ qua (rỗng/đọc lỗi).")
                continue

            data = self.ask_llm_for_one_doc(messages_ctx, doc_text)
            if (
                (not data)
                or ("test_cases" not in data)
                or (not isinstance(data["test_cases"], list))
            ):
                print("    Phản hồi không hợp lệ hoặc không có 'test_cases'.")
                continue

            n = len(data["test_cases"])
            merged["test_cases"].extend(data["test_cases"])
            total_files += 1
            total_items += n
            print(f"   ✓ Nhận {n} case")

        if total_items == 0:
            print("\n Không có test_cases nào để lưu.")
            return

        # 5) Hậu xử lý: renumber S_id nếu bật
        if renumber:
            merged = self.renumber_testcases(
                merged,
                start=start_index,
                width=id_width,
                prefix=id_prefix,
            )

        # 6) Lưu một file JSON duy nhất
        out_file = Path(out_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)

        print("\n================ KẾT QUẢ ================")
        print(f"• Số file JSON xử lý: {total_files}/{len(json_files)}")
        print(f"• Tổng test_cases:   {total_items}")
        print(f"• Đã lưu:            {out_file}")

    def run_for_objects(
        self,
        prompt_file: str,
        objects: List[dict | list],
        out_path: str,
        renumber: bool = True,
        start_index: int = 1,
        id_width: int = 3,
        id_prefix: str = "S_",
    ) -> Dict[str, Any] | None:
        # 1) Parse CHAIN
        chains = self.parse_prompt_file(prompt_file)
        if not chains:
            print(" Không tìm thấy CHAIN trong prompt_file.")
            return None

        # 2) Phase 1: gửi CHAIN (LLM lắng nghe)
        messages_ctx = self.send_all_chains_once(chains)

        # 3) Lặp qua list[dict] và gọi LLM lần lượt
        merged: Dict[str, Any] = {"test_cases": []}
        total_items = 0
        total_objs = 0

        for idx, obj in enumerate(objects, 1):
            print(f"\n→ [{idx}/{len(objects)}] Gửi object #{idx}")
            try:
                json_text = json.dumps(obj, ensure_ascii=False, indent=2)
            except Exception as e:
                print(f"   Bỏ qua (không dump được JSON): {e}")
                continue

            data = self.ask_llm_for_one_doc(messages_ctx, json_text)
            if (
                (not data)
                or ("test_cases" not in data)
                or (not isinstance(data["test_cases"], list))
            ):
                print("   Phản hồi không hợp lệ hoặc không có 'test_cases'.")
                continue

            n = len(data["test_cases"])
            merged["test_cases"].extend(data["test_cases"])
            total_items += n
            total_objs += 1
            print(f"   ✓ Nhận {n} case")

        if total_items == 0:
            print("\n Không có test_cases nào để lưu.")
            return None

        # 4) Hậu xử lý: renumber S_id nếu bật
        if renumber:
            merged = self.renumber_testcases(
                merged,
                start=start_index,
                width=id_width,
                prefix=id_prefix,
            )

        # 5) Ghi ra file (giữ nguyên hành vi giống .run)
        out_file = Path(out_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)

        print("\n================ KẾT QUẢ (objects) ================")
        print(f"• Số object xử lý:  {total_objs}/{len(objects)}")
        print(f"• Tổng test_cases:  {total_items}")
        print(f"• Đã lưu:           {out_file}")

        return merged


# ---------------- CLI ----------------
def main():
    ap = argparse.ArgumentParser(
        description="Gửi CHAIN trước, rồi lần lượt gửi JSON và gộp + đánh lại S_id. (Gemini)"
    )
    ap.add_argument("--prompt", default="prompt.txt", help="Đường dẫn prompt.txt")
    ap.add_argument(
        "--json_dir", default="extract_JSON", help="Thư mục chứa các JSON cần gửi"
    )
    ap.add_argument(
        "--out", default="merged_test_cases.json", help="Đường dẫn file JSON đầu ra"
    )
    ap.add_argument(
        "--no_renumber", action="store_true", help="Tắt hậu xử lý đánh lại S_id"
    )
    ap.add_argument(
        "--start_index", type=int, default=1, help="Chỉ số bắt đầu (S_001 ~)"
    )
    ap.add_argument(
        "--id_width", type=int, default=3, help="Độ rộng zero-pad của số thứ tự"
    )
    ap.add_argument("--id_prefix", default="S_", help="Tiền tố S_id (mặc định 'S_')")

    # Optional knobs (không phá backward-compat)
    ap.add_argument("--temperature", type=float, default=0.2, help="Gemini temperature")
    ap.add_argument("--model", default="models/gemini-3-flash-preview", help="Gemini model name")

    args = ap.parse_args()

    runner = LLMTestCaseBatch(
        model=args.model,
        temperature=args.temperature,
    )
    runner.run(
        prompt_file=args.prompt,
        json_dir=args.json_dir,
        out_path=args.out,
        renumber=not args.no_renumber,
        start_index=args.start_index,
        id_width=args.id_width,
        id_prefix=args.id_prefix,
    )


if __name__ == "__main__":
    main()
