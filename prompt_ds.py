from openai import OpenAI
import json
import pandas as pd
from pathlib import Path
import os
from dotenv import load_dotenv
import re

load_dotenv()
client = OpenAI(
    api_key=os.getenv("DEEPSEEK_API_KEY"), base_url="https://api.deepseek.com"
)


def parse_prompt_file(prompt_file="prompt.txt"):
    """Parse prompt file thành các chains riêng biệt"""
    try:
        with open(prompt_file, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # Tách các chains dựa trên pattern "Chain1:", "Chain2:", etc.
        chains = {}
        chain_pattern = r'(Chain\d+):\s*\n(.*?)(?=Chain\d+:|$)'
        matches = re.findall(chain_pattern, content, re.DOTALL)
        
        for chain_name, chain_content in matches:
            chains[chain_name] = chain_content.strip()
        
        return chains
    except Exception as e:
        print(f"Lỗi đọc file prompt: {e}")
        return {}

def scan_extract_folder(folder_path="extract_COV"):
    """Quét folder extract_COV và trả về danh sách file .txt"""
    folder = Path(folder_path)
    if not folder.exists():
        print(f"Folder '{folder_path}' không tồn tại!")
        return []
    
    txt_files = list(folder.glob("*.txt"))
    if not txt_files:
        print(f"Không có file .txt nào trong folder '{folder_path}'!")
        return []
    
    return txt_files

def select_file(file_list):
    """Hiển thị danh sách file và cho phép người dùng chọn"""
    print("\nDanh sách file trong folder extract_COV:")
    print("-" * 60)
    
    for i, file_path in enumerate(file_list, 1):
        print(f"{i:2d}. {file_path.name}")
    
    print("-" * 60)
    
    while True:
        try:
            choice = input(f"Chọn file (1-{len(file_list)}): ").strip()
            index = int(choice) - 1
            
            if 0 <= index < len(file_list):
                return file_list[index]
            else:
                print(f"Vui lòng nhập số từ 1 đến {len(file_list)}")
        except ValueError:
            print("Vui lòng nhập số hợp lệ")
        except KeyboardInterrupt:
            print("\nĐã hủy thao tác")
            exit()

def read_file_content(file_path):
    """Đọc nội dung file"""
    try:
        content = file_path.read_text(encoding="utf-8")
        return content.strip()
    except Exception as e:
        print(f"Lỗi đọc file {file_path}: {e}")
        return None

def execute_prompt_chaining(file_content, chains):
    """Thực hiện prompt chaining với LLM"""
    messages = []
    
    print("\nBắt đầu quá trình Prompt Chaining...")
    print("=" * 60)
    
    # Gửi từng chain lần lượt
    chain_keys = sorted(chains.keys())  # Chain1, Chain2, Chain3, Chain4
    
    for i, chain_key in enumerate(chain_keys, 1):
        chain_content = chains[chain_key]
        print(f"\nĐang gửi {chain_key}...")
        print(f"Nội dung: {chain_content[:100]}...")
        
        try:
            # Thêm chain vào messages
            messages.append({"role": "user", "content": chain_content})
            
            response = client.chat.completions.create(
                model="deepseek-chat",
                messages=messages,
                temperature=0.3
            )
            
            assistant_response = response.choices[0].message.content
            messages.append({"role": "assistant", "content": assistant_response})
            
            print(f"{chain_key} đã được xử lý thành công")
            
        except Exception as e:
            print(f"Lỗi khi gửi {chain_key}: {e}")
            return None
    
    # Gửi prompt cuối cùng với file content
    print(f"\nĐang gửi requirement/use case cuối cùng...")
    final_prompt = f"""Hãy áp dụng tất cả các hướng dẫn trên để tạo test cases cho requirement/use case sau:

{file_content}

Chỉ trả về JSON **thuần** theo đúng format sau (không thêm mô tả, không markdown):

{{
  "test_cases": [
    {{
      "tc_id": "TC_001",
      "muc_tieu_kiem_thu": "string",
      "dieu_kien_tien_de": "string", 
      "buoc_thuc_hien": ["string"],
      "du_lieu_kiem_thu": "string",
      "ket_qua_mong_doi": "string"
    }}
  ]
}}"""
    
    try:
        messages.append({"role": "user", "content": final_prompt})
        
        final_response = client.chat.completions.create(
            model="deepseek-chat",
            messages=messages,
            temperature=0.2
        )
        
        return final_response.choices[0].message.content
        
    except Exception as e:
        print(f"Lỗi khi gửi prompt cuối: {e}")
        return None

def save_conversation_log(messages, file_path):
    """Lưu log cuộc hội thoại để debug"""
    try:
        log_content = []
        for i, msg in enumerate(messages):
            role = msg["role"].upper()
            content = msg["content"][:200] + "..." if len(msg["content"]) > 200 else msg["content"]
            log_content.append(f"[{i+1}] {role}:\n{content}\n{'-'*50}")
        
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write("\n\n".join(log_content))
        
        print(f"Đã lưu conversation log: {file_path}")
    except Exception as e:
        print(f"Không thể lưu log: {e}")

def main():
    print("OpenAI Test Case Generator với Prompt Chaining")
    print("=" * 60)
    
    # 1. Parse prompt file
    print("\nĐang đọc file prompt...")
    chains = parse_prompt_file()
    if not chains:
        return
    
    print(f"Đã parse được {len(chains)} chains: {', '.join(chains.keys())}")
    
    # 2. Quét folder extract_COV
    files = scan_extract_folder()
    if not files:
        return
    
    # 3. Cho phép người dùng chọn file
    selected_file = select_file(files)
    print(f"\nĐã chọn file: {selected_file.name}")
    
    # 4. Đọc nội dung file
    file_content = read_file_content(selected_file)
    if not file_content:
        return
    
    print(f"\nNội dung file ({len(file_content)} ký tự):")
    print("-" * 60)
    print(file_content[:300] + "..." if len(file_content) > 300 else file_content)
    print("-" * 60)
    
    # 5. Thực hiện prompt chaining
    raw_response = execute_prompt_chaining(file_content, chains)
    if not raw_response:
        return
    
    print("\nĐã nhận được kết quả từ OpenAI")
    
    # 6. Parse JSON response
    try:
        # Tìm JSON trong response (trong trường hợp có text thừa)
        json_start = raw_response.find('{')
        json_end = raw_response.rfind('}') + 1
        json_text = raw_response[json_start:json_end]
        
        data = json.loads(json_text)
        
    except json.JSONDecodeError as e:
        print(f"Không parse được JSON: {e}")
        print("Raw response:", raw_response[:500])
        return
    
    # 7. Chuyển đổi và lưu file
    try:
        rows = data["test_cases"]
        
        # Chuyển list bước thành text
        for r in rows:
            if isinstance(r["buoc_thuc_hien"], list):
                r["buoc_thuc_hien"] = "\n".join(r["buoc_thuc_hien"])
        
        df = pd.DataFrame(rows)
        
        # Tạo tên file output dựa trên tên file input
        base_name = selected_file.stem
        csv_file = f"test_cases_{base_name}.csv"
        excel_file = f"test_cases_{base_name}.xlsx"
        log_file = f"conversation_log_{base_name}.txt"
        
        df.to_csv(csv_file, index=False, encoding="utf-8-sig")
        df.to_excel(excel_file, index=False)
        
        print(f"\nĐã lưu thành công:")
        print(f"   {csv_file}")
        print(f"   {excel_file}")
        print(f"Tổng cộng: {len(rows)} test cases")
        
        # Hiển thị preview
        print(f"\nPreview test cases:")
        print("-" * 60)
        for i, row in enumerate(rows[:3], 1):
            print(f"{i}. {row['tc_id']}: {row['muc_tieu_kiem_thu']}")
        if len(rows) > 3:
            print(f"   ... và {len(rows)-3} test cases khác")
        
    except Exception as e:
        print(f"Lỗi khi xử lý data: {e}")
        print("Raw data:", data)

if __name__ == "__main__":
    main()
