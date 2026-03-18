import pandas as pd
import json
import sys
from pathlib import Path


def xlsx_to_json(input_xlsx, output_json):
    """Hàm chuyển đổi 1 file Excel sang JSON"""
    try:
        # Đọc file Excel (header=None để lấy index 0, 1)
        df = pd.read_excel(input_xlsx, header=None)

        data = []
        for _, row in df.iterrows():
            item = {
                "0": "" if pd.isna(row[0]) else str(row[0]),
                "1": "" if pd.isna(row[1]) else str(row[1]),
            }
            data.append(item)

        result = {"data": data}

        # Ghi ra file JSON
        with open(output_json, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        print(f"✅ Đã xong: {input_xlsx.name} -> {output_json.name}")
        return True

    except Exception as e:
        print(f"❌ Lỗi tại file '{input_xlsx.name}': {e}")
        return False


def process_folder(folder_path):
    """Hàm duyệt qua thư mục và chạy chuyển đổi"""
    folder = Path(folder_path)

    # 1. Kiểm tra thư mục có tồn tại không
    if not folder.exists() or not folder.is_dir():
        print(f"🚫 Đường dẫn không tồn tại hoặc không phải là thư mục: {folder_path}")
        return

    print(f"📂 Đang quét thư mục: {folder_path}")

    # 2. Tìm tất cả file .xlsx trong thư mục
    # Nếu muốn quét cả thư mục con, dùng folder.rglob("*.xlsx")
    excel_files = list(folder.glob("*.xlsx"))

    if not excel_files:
        print("⚠️ Không tìm thấy file .xlsx nào trong thư mục này.")
        return

    print(f"🔎 Tìm thấy {len(excel_files)} file Excel. Bắt đầu xử lý...\n" + "-" * 30)

    # 3. Duyệt qua từng file và chuyển đổi
    success_count = 0
    for file_path in excel_files:
        # Tạo tên file output cùng tên nhưng đổi đuôi thành .json
        output_path = file_path.with_suffix(".json")

        if xlsx_to_json(file_path, output_path):
            success_count += 1

    print("-" * 30)
    print(f"🏁 Hoàn tất! Thành công {success_count}/{len(excel_files)} file.")


if __name__ == "__main__":
    # --- CẤU HÌNH ĐƯỜNG DẪN THƯ MỤC TẠI ĐÂY ---

    # Điền đường dẫn thư mục chứa các file Excel
    input_folder = r"E:\uet\Test_again\document AI\1\sheets"

    # Gọi hàm xử lý
    process_folder(input_folder)
