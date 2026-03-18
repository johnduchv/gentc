import json
import sys
from pathlib import Path
from openpyxl import load_workbook


def xlsx_to_json_no_pandas(input_xlsx, output_json):
    """Hàm chuyển đổi không dùng pandas"""
    try:
        # Load workbook với openpyxl
        wb = load_workbook(filename=input_xlsx, data_only=True)
        ws = wb.active

        data = []
        for row in ws.iter_rows(min_row=1, max_col=2, values_only=True):
            item = {
                "0": "" if row[0] is None else str(row[0]),
                "1": "" if row[1] is None else str(row[1]),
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

    if not folder.exists() or not folder.is_dir():
        print(f"🚫 Đường dẫn không tồn tại hoặc không phải là thư mục: {folder_path}")
        return

    print(f"📂 Đang quét thư mục: {folder_path}")

    excel_files = list(folder.glob("*.xlsx"))

    if not excel_files:
        print("⚠️ Không tìm thấy file .xlsx nào trong thư mục này.")
        return

    print(f"🔎 Tìm thấy {len(excel_files)} file Excel. Bắt đầu xử lý...\n" + "-" * 30)

    success_count = 0
    for file_path in excel_files:
        output_path = file_path.with_suffix(".json")

        if xlsx_to_json_no_pandas(file_path, output_path):
            success_count += 1

    print("-" * 30)
    print(f"🏁 Hoàn tất! Thành công {success_count}/{len(excel_files)} file.")


if __name__ == "__main__":
    input_folder = r"E:\uet\Test_again\document AI\4\sheets"
    process_folder(input_folder)
