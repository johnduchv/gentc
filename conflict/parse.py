import pdfplumber
import json


def extract_paragraphs(pdf_path, y_threshold=8):
    result = {"pages": []}

    with pdfplumber.open(pdf_path) as pdf:
        for page_index, page in enumerate(pdf.pages):
            
            words = page.extract_words(use_text_flow=True)

            # ----- Group words thành lines -----
            lines = {}
            for w in words:
                key = round(w["top"], 1)
                lines.setdefault(key, []).append(w)

            # Sort line theo top
            sorted_lines = []
            for top in sorted(lines.keys()):
                line_words = sorted(lines[top], key=lambda x: x["x0"])
                
                text = " ".join(w["text"] for w in line_words)

                x0 = min(w["x0"] for w in line_words)
                x1 = max(w["x1"] for w in line_words)
                bottom = max(w["bottom"] for w in line_words)

                sorted_lines.append(
                    {"text": text, "top": top, "bottom": bottom, "x0": x0, "x1": x1}
                )

            # ----- Group lines thành paragraphs -----
            paragraphs = []
            current_para = []
            prev_bottom = None

            for line in sorted_lines:
                if prev_bottom is None:
                    current_para.append(line)
                else:
                    gap = line["top"] - prev_bottom

                    if gap <= y_threshold:
                        current_para.append(line)
                    else:
                        paragraphs.append(current_para)
                        current_para = [line]

                prev_bottom = line["bottom"]

            if current_para:
                paragraphs.append(current_para)

            # ----- Build JSON -----
            para_blocks = []

            for para in paragraphs:
                text = " ".join(l["text"] for l in para)

                x0 = min(l["x0"] for l in para)
                x1 = max(l["x1"] for l in para)
                top = min(l["top"] for l in para)
                bottom = max(l["bottom"] for l in para)

                para_blocks.append(
                    {
                        "text": text,
                        "bbox": {"x0": x0, "top": top, "x1": x1, "bottom": bottom},
                    }
                )

            result["pages"].append(
                {
                    "page_number": page_index + 1,
                    "width": page.width,
                    "height": page.height,
                    "paragraphs": para_blocks,
                }
            )

    return result


if __name__ == "__main__":
    pdf_path = r"D:\extractv3\input\test1-pages.pdf"
    data = extract_paragraphs(pdf_path)

    with open("output_paragraphs.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print("Done.")
