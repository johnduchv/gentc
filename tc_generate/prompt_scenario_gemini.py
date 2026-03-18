import os
import re
import json
import argparse
from pathlib import Path
from typing import List, Dict, Any, Optional
from dotenv import load_dotenv
import google.generativeai as genai

load_dotenv()


class LLMScenarioBatch:
    """
    Two-phase flow:
      Phase 1: gửi toàn bộ CHAIN (LLM lắng nghe)
      Phase 2: gửi từng JSON → yêu cầu trả về JSON scenarios
      Sau cùng: merge + renumber S_id
    """

    FINAL_PROMPT_TEMPLATE = """Hãy áp dụng tất cả các hướng dẫn trên để tạo scenarios cho requirement/use case sau (dữ liệu JSON):

{file_content}

Chỉ trả về JSON **thuần** theo đúng format sau (không thêm mô tả, không markdown):
Giữ nguyên nội dung của **caption**
Bám vào ngôn ngữ trong file_content, không suy dịch sang ngôn ngữ khác

{{
  "scenarios": [
    {{
      "UC_id": "caption",
      "S_id": "S_001",
      "Title": "string",
      "Precondition": "string",
      "Postcondition": "string",
      "Steps": ["string"],
      "Expected Result": "string"
    }}
  ]
}}
"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gemini-3-flash-preview",
        temperature: float = 0.2,
    ) -> None:

        self.api_key = api_key or os.getenv("GEMINI")
        if not self.api_key:
            raise ValueError("Không tìm thấy API key trong biến môi trường GEMINI")

        genai.configure(api_key=self.api_key)

        self.model = genai.GenerativeModel(
            model_name=model,
            generation_config={
                "temperature": temperature,
                "top_p": 1,
                "top_k": 1,
            },
        )

    # ---------------- Phase 1: Chains ----------------

    @staticmethod
    def parse_prompt_file(prompt_file: str) -> Dict[str, str]:
        try:
            with open(prompt_file, "r", encoding="utf-8") as f:
                content = f.read()

            chains = {}
            matches = re.findall(
                r"(Chain\d+):\s*\n(.*?)(?=Chain\d+:|$)", content, re.DOTALL
            )

            for name, body in matches:
                chains[name] = body.strip()

            return chains
        except Exception as e:
            print(f"Lỗi đọc prompt file: {e}")
            return {}

    def send_all_chains_once(self, chains: Dict[str, str]):
        """
        Gemini không cần giữ chat history phức tạp như OpenAI.
        Ta gộp toàn bộ chains thành một system context.
        """

        ordered = [chains[k] for k in sorted(chains.keys())]
        self.chain_context = "\n\n".join(ordered)

    # ---------------- Input ----------------

    @staticmethod
    def scan_json_folder(json_dir: str) -> List[Path]:
        p = Path(json_dir)
        if not p.exists():
            print(f"Thư mục '{json_dir}' không tồn tại.")
            return []
        return sorted(p.glob("*.json"))

    @staticmethod
    def read_json_as_text(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return path.read_text(encoding="utf-8-sig")
        except Exception as e:
            print(f"Lỗi đọc JSON {path.name}: {e}")
            return ""

    # ---------------- Gemini Call ----------------

    @staticmethod
    def _extract_first_json_block(text: str) -> Optional[str]:
        start = text.find("{")
        end = text.rfind("}") + 1
        if start == -1 or end <= 0:
            return None
        return text[start:end]

    def ask_llm_for_one_doc(self, json_text: str) -> Optional[Dict[str, Any]]:

        full_prompt = (
            self.chain_context
            + "\n\n"
            + self.FINAL_PROMPT_TEMPLATE.format(file_content=json_text)
        )

        try:
            response = self.model.generate_content(full_prompt)
            raw = (response.text or "").strip()

            json_block = self._extract_first_json_block(raw)
            if not json_block:
                print("Không tìm thấy JSON trong phản hồi.")
                return None

            return json.loads(json_block)

        except json.JSONDecodeError as e:
            print(f"JSONDecodeError: {e}")
            return None
        except Exception as e:
            print(f"Lỗi gọi Gemini: {e}")
            return None

    # ---------------- Renumber ----------------

    @staticmethod
    def _normalize_prefix(prefix: str) -> str:
        return prefix if prefix.endswith("_") else prefix + "_"

    @classmethod
    def renumber_testcases(
        cls,
        merged: Dict[str, Any],
        start: int = 1,
        width: int = 3,
        prefix: str = "S_",
        key: str = "scenarios",
        id_field: str = "S_id",
    ) -> Dict[str, Any]:

        prefix = cls._normalize_prefix(prefix)
        items = merged.get(key, [])

        counter = start
        for obj in items:
            obj[id_field] = f"{prefix}{str(counter).zfill(width)}"
            counter += 1

        return merged

    # ---------------- Orchestrator ----------------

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

        chains = self.parse_prompt_file(prompt_file)
        if not chains:
            return

        self.send_all_chains_once(chains)

        json_files = self.scan_json_folder(json_dir)
        if not json_files:
            return

        merged: Dict[str, Any] = {"scenarios": []}
        total_items = 0

        for idx, path in enumerate(json_files, 1):
            print(f"\n→ [{idx}/{len(json_files)}] Gửi: {path.name}")

            doc_text = self.read_json_as_text(path)
            if not doc_text.strip():
                continue

            data = self.ask_llm_for_one_doc(doc_text)

            if not data or "scenarios" not in data:
                print("Phản hồi không hợp lệ.")
                continue

            merged["scenarios"].extend(data["scenarios"])
            total_items += len(data["scenarios"])

        if total_items == 0:
            print("Không có scenarios nào.")
            return

        if renumber:
            merged = self.renumber_testcases(
                merged,
                start=start_index,
                width=id_width,
                prefix=id_prefix,
            )

        out_file = Path(out_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)

        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)

        print("\n===== DONE =====")
        print(f"Tổng scenarios: {total_items}")
        print(f"Saved: {out_file}")


# ---------------- CLI ----------------


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", default="prompt.txt")
    ap.add_argument("--json_dir", default="extract_JSON")
    ap.add_argument("--out", default="merged_scenarios.json")
    args = ap.parse_args()

    runner = LLMScenarioBatch()
    runner.run(
        prompt_file=args.prompt,
        json_dir=args.json_dir,
        out_path=args.out,
    )


if __name__ == "__main__":
    main()
