import os
from dotenv import load_dotenv
from openai import OpenAI

# Load biến môi trường
load_dotenv()

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY_2")

# Khởi tạo client DeepSeek
client = OpenAI(
    api_key=DEEPSEEK_API_KEY, base_url="https://api.deepseek.com"  # endpoint DeepSeek
)


def read_file_content(file_path: str) -> str:
    """Đọc nội dung file"""
    with open(file_path, "r", encoding="utf-8") as f:
        return f.read()


def chat_with_deepseek(prompt: str, file_path: str):
    """Gửi prompt + nội dung file lên DeepSeek"""

    file_content = read_file_content(file_path)

    full_prompt = f"""
{prompt}

====================
NỘI DUNG FILE:
====================

{file_content}
"""

    response = client.chat.completions.create(
        model="deepseek-chat",  # hoặc deepseek-coder nếu cần code
        messages=[
            {"role": "system", "content": "Bạn là một chuyên gia phân tích tài liệu."},
            {"role": "user", "content": full_prompt},
        ],
        temperature=0.3,
        max_tokens=2048,
    )

    return response.choices[0].message.content


if __name__ == "__main__":
    user_prompt = """
        định nghĩa toán học chính thức cho Property Graph: 
        G=(N,E,ρ,λ,σ) trong đó:
        N: tập hợp các nodes
        E: tập hợp các edges
        ρ: hàm mapping edges đến các node pairs
        λ: hàm mapping nodes/edges sang tập hợp labels
        σ: hàm mapping nodes/edges sang properties (key-value pairs)
        chuyển tài liệu thành graph
        xác định rõ các đối tượng:  functional; non-functional & usecase, actor.
        ngoài ra xác định thêm những yếu tố phủ định trong tài liệu, cũng là mối liên hệ, ví dụ: "hệ thống không có chức năng A".. thì vẫn là 1 mối liên hệ.
        ======    
    """
    file_path = r"D:\extractv3\conflict\output_paragraphs.json"

    result = chat_with_deepseek(user_prompt, file_path)
    print(result)
