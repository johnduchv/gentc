import json
from pathlib import Path
import shutil


def merge_and_create_new(
    folder1_path, folder2_path, output_folder_name="merged_result"
):
    """
    Tạo file mới từ việc merge, không ghi đè file gốc
    """
    folder1 = Path(folder1_path)
    folder2 = Path(folder2_path)

    # Tạo thư mục đầu ra
    output_folder = folder1.parent / output_folder_name
    output_folder.mkdir(exist_ok=True)
    print(f"📂 Thư mục đầu ra: {output_folder}")

    files1 = sorted(folder1.glob("*.json"))
    files2 = sorted(folder2.glob("*.json"))

    print(f"🔢 Số file: {len(files1)} (gốc) + {len(files2)} (data mới)")

    for i, (f1, f2) in enumerate(zip(files1, files2), 1):
        print(f"\n🔄 [{i}] {f1.name}")

        try:
            # Đọc dữ liệu
            with open(f1, "r", encoding="utf-8") as file:
                json1 = json.load(file)

            with open(f2, "r", encoding="utf-8") as file:
                json2 = json.load(file)

            # Lấy data từ file 2
            new_data = json2.get("data", [])

            # Chèn data mới vào cuối data cũ
            if "data" not in json1:
                json1["data"] = []

            original_count = len(json1["data"])
            json1["data"].extend(new_data)
            new_count = len(json1["data"])

            # Lưu file mới
            output_path = output_folder / f1.name
            with open(output_path, "w", encoding="utf-8") as file:
                json.dump(json1, file, ensure_ascii=False, indent=2)

            print(f"   ✅ Đã chèn {len(new_data)} mục ({original_count} → {new_count})")
            print(f"   💾 Đã lưu: {output_path.name}")

        except Exception as e:
            print(f"   ❌ Lỗi: {e}")

    print(f"\n🎉 Hoàn thành! Đã tạo {min(len(files1), len(files2))} file trong:")
    print(f"   {output_folder}")


# Chạy chương trình
if __name__ == "__main__":
    # Đường dẫn của bạn
    folder_original = r"D:\extractv3\Act\documentAI\table\4"
    folder_new_data = r"E:\uet\Test_again\documentAI\3\sheets\json"

    merge_and_create_new(folder_original, folder_new_data, "merged_final")
