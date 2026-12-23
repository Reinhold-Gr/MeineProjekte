# Struktur

```
Testprojekte_venv/
|
|-- src/
|   |-- Find_Name.py
|   |-- update_mapping.py
|   |-- anonymizer.py
|   |-- deanonym_docx.py
|   |
|   `-- utils/
|       |-- file_ops.py
|       |-- mapping_ops.py
|       `-- docx_ops.py
|
|-- data/
|   |-- input.docx
|   |-- Mapping.json
|   `-- test_mapping.json
|
|-- logs/
|
|-- tests/
|
|-- build/
|
`-- dist/
```

# Programme

| Script | Benötigt python-docx | Benötigt spaCy | Benötigt docx2txt |
| --- | --- | --- | --- |
| Find_Name.py | ✔ | ✔ | ❌ |
| anonymizer.py | ✔ | ✔ | ❌ |
| deanonym_docx.py | ✔ | ❌ (optional) | ❌ |
| update_mapping.py | ❌ | ❌ | ❌ |

