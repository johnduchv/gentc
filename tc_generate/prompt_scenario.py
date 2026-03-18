# batch_json_pipeline_openai.py
import os
import re
import json
import argparse
from pathlib import Path
from typing import List, Dict, Any, Optional
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()


class LLMScenarioBatch:
    """
    Two-phase flow:
      Phase 1: gửi toàn bộ CHAIN (LLM lắng nghe / không trả lời dài)
      Phase 2: lần lượt gửi NỘI DUNG JSON (text) → yêu cầu trả về JSON scenarios
    Sau cùng: gộp tất cả scenarios và hậu xử lý đánh lại s_id: s_001, s_002, ...
    """

    FINAL_PROMPT_TEMPLATE = """Hãy áp dụng tất cả các hướng dẫn trên để tạo scenarios cho requirement/use case sau (dữ liệu JSON):

{file_content}

Chỉ trả về JSON **thuần** theo đúng format sau (không thêm mô tả, không markdown):
Giữ nguyên nội dung của **caption**
Bám vào ngôn ngữ trong file_content, không suy dịch sang ngôn ngữ khác
{{
  "scenarios": [
    {{
      "UC_id": "caption" || "3.4.1 Đăng nhập vào ứng dụng" || "Bảng 3.4.2 Đăng ký tài khoản",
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
        model: str = "gpt-4.1",
        temperature: float = 0.2,
    ) -> None:
        self.client = OpenAI(
            api_key=api_key or os.getenv("OPENAI"),
        )
        self.model = model
        self.temperature = temperature

    # ---------- CHAIN utils ----------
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

    def send_all_chains_once(self, chains: Dict[str, str]) -> List[Dict[str, str]]:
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

        for chain_key in sorted(chains.keys()):
            chain_content = chains[chain_key]
            messages.append({"role": "user", "content": chain_content})
            try:
                _ = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=0.2,
                    max_tokens=1,
                )
            except Exception as e:
                print(f"Lỗi khi gửi {chain_key}: {e}")

        return messages

    # ---------- Input scanning ----------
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

    # ---------- LLM ----------
    @staticmethod
    def _extract_first_json_block(text: str) -> Optional[str]:
        start = text.find("{")
        end = text.rfind("}") + 1
        if start == -1 or end <= 0:
            return None
        return text[start:end]

    def ask_llm_for_one_doc(
        self, messages_ctx: List[Dict[str, str]], json_text: str
    ) -> Optional[Dict[str, Any]]:
        final_prompt = self.FINAL_PROMPT_TEMPLATE.format(file_content=json_text)
        msgs = list(messages_ctx) + [{"role": "user", "content": final_prompt}]

        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=msgs,
                temperature=self.temperature,
            )

            raw = (resp.choices[0].message.content or "").strip()
            json_block = self._extract_first_json_block(raw)
            if not json_block:
                print("Không tìm thấy JSON trong phản hồi.")
                return None

            return json.loads(json_block)

        except Exception as e:
            print(f"Lỗi gọi OpenAI: {e}")
            return None

    # ---------- Renumber ----------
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
        key: str = "scenarios",
        id_field: str = "S_id",
    ) -> Dict[str, Any]:
        prefix = cls._normalize_prefix(prefix)
        items = merged.get(key, [])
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

        chains = self.parse_prompt_file(prompt_file)
        if not chains:
            return

        messages_ctx = self.send_all_chains_once(chains)

        json_files = self.scan_json_folder(json_dir)
        if not json_files:
            return

        merged: Dict[str, Any] = {"scenarios": []}

        for idx, path in enumerate(json_files, 1):
            print(f"\n→ [{idx}/{len(json_files)}] Gửi: {path.name}")

            doc_text = self.read_json_as_text(path)
            if not doc_text.strip():
                continue

            data = self.ask_llm_for_one_doc(messages_ctx, doc_text)
            if not data or "scenarios" not in data:
                continue

            merged["scenarios"].extend(data["scenarios"])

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

        print(f"\nĐã lưu: {out_file}")


# ---------------- CLI ----------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", default="prompt.txt")
    ap.add_argument("--json_dir", default="extract_JSON")
    ap.add_argument("--out", default="merged_scenarios.json")
    ap.add_argument("--no_renumber", action="store_true")
    ap.add_argument("--start_index", type=int, default=1)
    ap.add_argument("--id_width", type=int, default=3)
    ap.add_argument("--id_prefix", default="S_")
    args = ap.parse_args()

    runner = LLMScenarioBatch()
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
