from docx import Document
import json

mapping = {}
counter = 1

def anonymize_text(text):
    global counter
    for name in names:
        if name in text:
            if name not in mapping:
                mapping[name] = f"#{counter}#"
                counter += 1
            text = text.replace(name, mapping[name])
    return text


 
doc = Document("input.docx")

for p in doc.paragraphs:
    p.text = anonymize_text(p.text)

for table in doc.tables:
    for row in table.rows:
        for cell in row.cells:
            cell.text = anonymize_text(cell.text)

doc.save("anonymized.docx")

with open("mapping.json", "w") as f:
    json.dump(mapping, f, indent=2)
