import os
import json

INPUT_DIR = r"D:\extractv3\Act\docling\table\4"
OUTPUT_DIR = r"C:\Users\Admin\Downloads\html\docling\4"

os.makedirs(OUTPUT_DIR, exist_ok=True)


def json_data_to_html_table(data):
    html = ["<table>"]

    for row in data:
        key = str(row.get("0", "")).replace("\n", " ")
        value = str(row.get("1", "")).replace("\n", " ")

        html.append("    <tr>")
        html.append(f"        <td>{key}</td>")
        html.append(f"        <td>{value}</td>")
        html.append("    </tr>")

    html.append("</table>")
    return "\n".join(html)


for filename in os.listdir(INPUT_DIR):
    if filename.endswith(".json"):
        input_path = os.path.join(INPUT_DIR, filename)

        with open(input_path, "r", encoding="utf-8") as f:
            content = json.load(f)

        if "data" not in content:
            print(f"⚠️ Bỏ qua {filename} (không có key 'data')")
            continue

        html_table = json_data_to_html_table(content["data"])

        output_filename = filename.replace(".json", ".html")
        output_path = os.path.join(OUTPUT_DIR, output_filename)

        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_table)

        print(f"✅ Đã tạo {output_filename}")
