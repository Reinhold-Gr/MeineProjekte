import spacy
from docx import Document
import re

nlp = spacy.load("de_core_news_lg")

# ------------------------------------------------------------
# Nur echte Personennamen erkennen (Variante A)
# ------------------------------------------------------------
def is_real_person(entity_text):
    text = entity_text.strip()

    blacklist = {
        "Die Mutter", "Der Vater", "Der Sohn", "Die Tochter",
        "Die Familie", "Der Haushalt", "Im Gespräch", "Im Rahmen",
        "Zu Beginn", "Nach Angaben", "Diese Aspekte", "Dieser Aspekt",
        "Methodisches Vorgehen", "Gewaltfreie Erziehung"
    }
    if text in blacklist:
        return False

    patterns = [
        r"^(Herr|Frau)\s+[A-ZÄÖÜ][a-zäöüß]+\.?$",
        r"^(Herrn)\s+[A-ZÄÖÜ][a-zäöüß]+\.?$",
        r"^[A-ZÄÖÜ][a-zäöüß]+$",
        r"^[A-ZÄÖÜ][a-zäöüß]+\s+[A-ZÄÖÜ][a-zäöüß]+$",
    ]

    return any(re.match(p, text) for p in patterns)

# ------------------------------------------------------------
# Vollständige DOCX-Extraktion (Absätze + Tabellen + Kopf/Fuß)
# ------------------------------------------------------------
def extract_text(path):
    doc = Document(path)
    full_text = []

    # Normale Absätze
    for para in doc.paragraphs:
        if para.text.strip():
            full_text.append(para.text)

    # Tabellen
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip():
                    full_text.append(cell.text)

    # Kopfzeilen
    for section in doc.sections:
        header = section.header
        for para in header.paragraphs:
            if para.text.strip():
                full_text.append(para.text)

    # Fußzeilen
    for section in doc.sections:
        footer = section.footer
        for para in footer.paragraphs:
            if para.text.strip():
                full_text.append(para.text)

    return "\n".join(full_text)

# ------------------------------------------------------------
# Namen finden
# ------------------------------------------------------------
def find_names(text):
    doc = nlp(text)
    persons = set()

    for ent in doc.ents:
        if ent.label_ == "PERSON" and is_real_person(ent.text):
            persons.add(ent.text)

    return persons

# ------------------------------------------------------------
# Hauptprogramm
# ------------------------------------------------------------
if __name__ == "__main__":
    print("Datei eingeben:")
    file = input("DOCX: ").strip()

    text = extract_text(file)
    names = find_names(text)

    print("\nGefundene echte Personennamen:")
    for n in sorted(names):
        print(" -", n)
