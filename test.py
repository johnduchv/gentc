

# test_api_key.py
from openai import OpenAI

# Gán API key trực tiếp
API_KEY = "sk-f80cfd7666f7461a9270f2a7a56f4eee"


# Khởi tạo client
client = OpenAI(api_key=API_KEY, base_url="https://api.deepseek.com/v1")


def main():
    try:
        # Gọi thử 1 request rất đơn giản
        resp = client.chat.completions.create(
            model="deepseek-chat",
            messages=[{"role": "user", "content": "Xin chào, đây là test API key"}],
            max_tokens=20,
        )
        print("✅ Kết nối thành công. Trả về:")
        print(resp.choices[0].message.content)
    except Exception as e:
        print("❌ Lỗi:", e)


if __name__ == "__main__":
    main()
