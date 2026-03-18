import json
from pathlib import Path
import shutil
from datetime import datetime


def smart_replace_data(folder1_path, folder2_path):
    """
    Thay thế chỉ phần 'data', giữ nguyên tất cả các field khác
    và tạo bản sao lưu tự động với timestamp
    """
    folder1 = Path(folder1_path)
    folder2 = Path(folder2_path)

    # Tạo thư mục sao lưu với timestamp
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_folder = folder1.parent / f"backup_{folder1.name}_{timestamp}"
    backup_folder.mkdir(exist_ok=True)

    print(f"📦 Thư mục sao lưu: {backup_folder}")

    files1 = sorted(folder1.glob("*.json"))
    files2 = sorted(folder2.glob("*.json"))

    print(f"\n🔢 Tìm thấy {len(files1)} file gốc và {len(files2)} file data mới")

    stats = {"total": 0, "success": 0, "error": 0, "data_replaced": 0}

    for i, (file_original, file_newdata) in enumerate(zip(files1, files2), 1):
        stats["total"] += 1
        print(f"\n[{i}] 📄 {file_original.name}")

        try:
            # 1. Sao lưu file gốc
            shutil.copy2(file_original, backup_folder / file_original.name)

            # 2. Đọc file gốc
            with open(file_original, "r", encoding="utf-8") as f:
                original_json = json.load(f)

            # 3. Đọc file data mới
            with open(file_newdata, "r", encoding="utf-8") as f:
                newdata_json = json.load(f)

            # 4. Kiểm tra và lấy data mới
            if "data" not in newdata_json:
                print(f"   ⚠️ File data mới không có key 'data', bỏ qua")
                continue

            # 5. Lưu số liệu thống kê
            old_data_count = len(original_json.get("data", []))
            new_data = newdata_json["data"]

            # 6. THAY THẾ data (chỉ thay thế field 'data')
            original_json["data"] = new_data

            # 7. Ghi đè file gốc
            with open(file_original, "w", encoding="utf-8") as f:
                json.dump(original_json, f, ensure_ascii=False, indent=2)

            # 8. Cập nhật thống kê
            stats["success"] += 1
            stats["data_replaced"] += len(new_data)

            print(f"   ✅ Đã thay thế: {old_data_count} → {len(new_data)} mục")
            print(f"   📊 Giữ nguyên: table_id, description, pages, rows, columns...")

        except json.JSONDecodeError as e:
            print(f"   ❌ Lỗi JSON: {e}")
            stats["error"] += 1
        except Exception as e:
            print(f"   ❌ Lỗi: {e}")
            stats["error"] += 1

    # Hiển thị báo cáo
    print("\n" + "=" * 60)
    print("📊 BÁO CÁO THAY THẾ:")
    print(f"   📁 Tổng số file: {stats['total']}")
    print(f"   ✅ Thành công: {stats['success']}")
    print(f"   ❌ Lỗi: {stats['error']}")
    print(f"   📊 Tổng data mới: {stats['data_replaced']} mục")
    print(f"\n📦 Bản sao lưu đã được lưu tại:")
    print(f"   {backup_folder}")

    # Tạo file log
    log_file = backup_folder / "replace_log.txt"
    with open(log_file, "w", encoding="utf-8") as f:
        f.write(
            f"THAY THẾ DATA JSON - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        )
        f.write("=" * 50 + "\n")
        f.write(f"Folder gốc: {folder1}\n")
        f.write(f"Folder data mới: {folder2}\n")
        f.write(f"Tổng file: {stats['total']}\n")
        f.write(f"Thành công: {stats['success']}\n")
        f.write(f"Lỗi: {stats['error']}\n")
        f.write(f"Data mới: {stats['data_replaced']} mục\n")

    print(f"\n📝 File log: {log_file.name}")


# Chạy chương trình
if __name__ == "__main__":
    # Cấu hình đường dẫn
    FOLDER_GOC = r"D:\extractv3\Act\documentAI\table\4"
    FOLDER_DATA_MOI = r"E:\uet\Test_again\documentAI\4\sheets\json"


    print("🔄 CHƯƠNG TRÌNH THAY THẾ DATA JSON")
    print("=" * 60)
    print(f"📁 Gốc: {FOLDER_GOC}")
    print(f"📁 Mới: {FOLDER_DATA_MOI}")
    print("=" * 60)

    confirm = input("⚠️  Bạn có chắc muốn THAY THẾ HOÀN TOÀN data? (yes/no): ")

    if confirm.lower() == "yes":
        smart_replace_data(FOLDER_GOC, FOLDER_DATA_MOI)
    else:
        print("❌ Đã hủy thao tác")
