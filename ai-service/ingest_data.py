"""Загрузка эталонных инструкций в Qdrant.

Каждая инструкция режется по подразделам («1.3. Место примыкания…» или
автонумерованный жирный заголовок Word). На документ дополнительно
кладётся одна «карточка» (kind=profile) — по ней ai_engine подбирает
инструкции, похожие на текущий техпаспорт.
"""

import hashlib
import os
import re

import docx
from docx.oxml.ns import qn
from dotenv import load_dotenv
from langchain_core.documents import Document
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_qdrant import QdrantVectorStore

load_dotenv()

COLLECTION_NAME = "station_instructions"
DOCS_DIR = os.getenv("REFERENCE_DOCS_DIR", "./reference_docs")
QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant:6333")

MAX_CHUNK_CHARS = 4000
PROFILE_CHARS = 2000

_SECTION_RE = re.compile(r"^РАЗДЕЛ\s*(\d+)", re.IGNORECASE)
_SUBSECTION_RE = re.compile(r"^\d{1,2}\.\d{1,2}\.?\s+(\S.*)$")
_DEEPER_RE = re.compile(r"^\d{1,2}\.\d{1,2}\.\d")


def _auto_numbered_heading(paragraph, text: str) -> bool:
    """Заголовок с автонумерацией Word: номера в тексте нет, но абзац жирный и короткий."""
    if len(text) > 120 or text.endswith((".", ";", ":", ",")):
        return False
    if paragraph._p.find(".//" + qn("w:numPr")) is None:
        return False
    runs = [r for r in paragraph.runs if r.text.strip()]
    return bool(runs) and all(r.bold for r in runs)


def _subsection_title(paragraph, text: str) -> str | None:
    if _DEEPER_RE.match(text) or len(text) > 200:
        return None
    m = _SUBSECTION_RE.match(text)
    if m:
        return m.group(1).strip()
    if _auto_numbered_heading(paragraph, text):
        return text
    return None


def parse_docx(file_path: str) -> list[Document]:
    source = os.path.basename(file_path)
    doc = docx.Document(file_path)

    chunks: list[Document] = []
    section = 0
    title = None
    lines: list[str] = []
    section_1_text: list[str] = []

    def flush():
        if section and title and lines:
            # Заголовок внутри текста, чтобы поиск по названию подраздела находил этот фрагмент
            chunks.append(Document(
                page_content=f"{title}\n" + "\n".join(lines)[:MAX_CHUNK_CHARS],
                metadata={"kind": "subsection", "source": source, "section": section, "title": title},
            ))

    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if not text:
            continue

        m = _SECTION_RE.match(text)
        if m:
            flush()
            section, title, lines = int(m.group(1)), None, []
            continue
        if not section:
            continue  # титульный лист и лист согласования

        if section == 1:
            section_1_text.append(text)

        sub = _subsection_title(paragraph, text)
        if sub:
            flush()
            title, lines = sub, []
        elif title:
            lines.append(text)
    flush()

    profile = Document(
        page_content=f"{source}\n" + "\n".join(section_1_text)[:PROFILE_CHARS],
        metadata={"kind": "profile", "source": source},
    )
    return [profile] + chunks


def main():
    print(f"Загрузка эталонных инструкций из {DOCS_DIR} в {QDRANT_URL}...")

    if not os.path.exists(DOCS_DIR):
        print(f"Ошибка: нет папки '{DOCS_DIR}' с файлами .docx")
        return

    all_chunks: list[Document] = []
    seen_hashes: set[str] = set()
    for filename in sorted(os.listdir(DOCS_DIR)):
        if not filename.endswith(".docx") or filename.startswith("~$"):
            continue
        filepath = os.path.join(DOCS_DIR, filename)
        chunks = parse_docx(filepath)
        # Одна и та же инструкция может лежать под разными именами файлов
        digest = hashlib.sha1("".join(c.page_content for c in chunks[1:]).encode()).hexdigest()
        if digest in seen_hashes:
            print(f"  пропуск дубликата: {filename}")
            continue
        seen_hashes.add(digest)
        print(f"  {filename}: подразделов {len(chunks) - 1}")
        all_chunks.extend(chunks)

    if not all_chunks:
        print("Не найдено ни одного .docx файла")
        return

    print(f"Всего фрагментов: {len(all_chunks)}. Отправка векторов в Qdrant...")
    embeddings = HuggingFaceEmbeddings(model_name="cointegrated/rubert-tiny2")
    QdrantVectorStore.from_documents(
        all_chunks,
        embeddings,
        url=QDRANT_URL,
        collection_name=COLLECTION_NAME,
        force_recreate=True,
    )
    print("Загрузка завершена.")


if __name__ == "__main__":
    main()
