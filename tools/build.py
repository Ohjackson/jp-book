#!/usr/bin/env python3
"""jp-book 책 묶음을 만든다.

- sources/original/*.txt  : 직접 쓴 글. 머리 `# key: value`, `## 장 제목`, 한 줄 = 한 문장(`일본어|한국어`), 빈 줄 = 새 문단.
- sources/aozora.json     : 아오조라 문고 작품 목록. 원문은 sources/aozora-cache/<id>.txt (UTF-8)에 둔다.
                            `--fetch`를 주면 없는 원문을 아오조라 문고 카드 페이지에서 받아 캐시에 넣는다.
                            新字新仮名이 아니거나 저작권이 남아 있는 작품은 받지 않는다.

결과: books/<id>.json (책 형식 v2) 과 catalog.json (서재 목록, 형식 v1).
후리가나는 넣지 않는다 (앱이 읽을 때 자동으로 붙인다).
"""

import argparse
import hashlib
import io
import json
import re
import sys
import unicodedata
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "sources"
BOOKS = ROOT / "books"
CACHE = SOURCES / "aozora-cache"

LEVEL_NAMES = {"beginner": "초급", "intermediate": "중급", "advanced": "고급"}
LEVEL_NOTES = {
    "beginner": "N5~N4 · 짧고 쉬운 글",
    "intermediate": "N3 전후 · 짧은 동화와 단편",
    "advanced": "N2~N1 · 근대 문학",
}
LEVEL_ORDER = list(LEVEL_NAMES)


# ── 문장 나누기 (앱의 YomuJapanese.sentences와 같은 규칙) ──────────────────────

def split_sentences(paragraph: str) -> list[str]:
    result, current, depth = [], "", 0

    def flush():
        nonlocal current
        text = current.strip()
        if text:
            result.append(text)
        current = ""

    for ch in paragraph:
        current += ch
        if ch in "「『（(":
            depth += 1
        elif ch in "」』）)":
            depth = max(depth - 1, 0)
            if depth == 0 and ch in "」』":
                flush()
        elif ch in "。！？!?":
            if depth == 0:
                flush()
    flush()
    merged = []
    for sentence in result:
        if merged and (sentence.startswith("と") or sentence.startswith("って")) and merged[-1].endswith("」"):
            merged[-1] += sentence
        else:
            merged.append(sentence)
    return merged


# ── 직접 쓴 글 ────────────────────────────────────────────────────────────────

def read_original(path: Path) -> tuple[dict, list]:
    meta, chapters = {}, []
    chapter, paragraph = None, []

    def close_paragraph():
        nonlocal paragraph
        if paragraph:
            chapter["paragraphs"].append({"sentences": paragraph})
            paragraph = []

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("## "):
            if chapter:
                close_paragraph()
            chapter = {"title": line[3:].strip(), "paragraphs": []}
            chapters.append(chapter)
        elif line.startswith("# "):
            key, _, value = line[2:].partition(":")
            meta[key.strip()] = value.strip()
        elif not line:
            if chapter:
                close_paragraph()
        else:
            text, _, translation = line.partition("|")
            sentence = {"text": text.strip()}
            if translation.strip():
                sentence["translation"] = translation.strip()
            paragraph.append(sentence)
    if chapter:
        close_paragraph()
    return meta, chapters


# ── 아오조라 문고 ─────────────────────────────────────────────────────────────

HEADING = re.compile(r"［＃「(.+?)」は[大中小]見出し］")
NOTE = re.compile(r"［＃[^］]*］")
# 외자 주기: ※［＃「にんべん＋參」、第4水準2-1-79］ / ※［＃アステリズム、1-12-94］ / ※［＃「…」、U+4E98、…］
GAIJI = re.compile(r"※［＃([^］]*?)］")
GAIJI_JIS = re.compile(r"(?:第[34]水準)?([12])-(\d{1,2})-(\d{1,2})")
GAIJI_UCS = re.compile(r"U\+([0-9A-Fa-f]{4,6})")
GAIJI_NAMES = {"感嘆符三つ": "！！！"}
# 숫자만 있는 줄 (見出し 주기 없이 장 번호만 둔 작품)
BARE_NUMBER = re.compile(r"[一二三四五六七八九十]+")
# 〔〕 안의 악센트 분해 표기: le`ve → lève, VALE'RY → VALÉRY
ACCENT = re.compile(r"([A-Za-z])([`'^:~])")
ACCENT_MARKS = {"`": "\u0300", "'": "\u0301", "^": "\u0302", ":": "\u0308", "~": "\u0303"}


def gaiji_char(match: re.Match) -> str:
    """외자 주기를 실제 글자로 바꾼다 (JIS X 0213 면-구-점 또는 U+XXXX). 바꿀 수 없으면 지운다."""
    note = match.group(1)
    ucs = GAIJI_UCS.search(note)
    if ucs:
        return chr(int(ucs.group(1), 16))
    jis = GAIJI_JIS.search(note)
    if jis:
        men, ku, ten = (int(g) for g in jis.groups())
        code = bytes([ku + 0xA0, ten + 0xA0])
        try:
            return (code if men == 1 else b"\x8f" + code).decode("euc_jis_2004")
        except UnicodeDecodeError:
            return ""
    for name, char in GAIJI_NAMES.items():
        if note.startswith(name):
            return char
    return ""


def accent_text(match: re.Match) -> str:
    def combine(m: re.Match) -> str:
        if m.group(1) in "aeiouyAEIOUYnN":
            return unicodedata.normalize("NFC", m.group(1) + ACCENT_MARKS[m.group(2)])
        return m.group(0)
    return ACCENT.sub(combine, match.group(1))


LONG_SENTENCE = 200  # 이보다 긴 문장은 「」 대사 안의 「。！？」에서도 나눈다


def split_long_quote(sentence: str) -> list[str]:
    """200자를 넘는 문장만, 가장 바깥 「」(『』) 대사 안의 문장 끝에서 나눈다.
    앱은 문장 단위로 듣기·읽던 위치·낱말 카드 예문을 다뤄서, 수천 자짜리 대사 한 덩어리는 쓰기 어렵다.
    여는 따옴표는 첫 조각에, 닫는 따옴표와 「と言った」 같은 꼬리는 마지막 조각에 남는다. 짧은 대사는 그대로 둔다."""
    if len(sentence) <= LONG_SENTENCE:
        return [sentence]
    pieces, current, depth = [], "", 0
    for i, ch in enumerate(sentence):
        current += ch
        if ch in "「『":
            depth += 1
        elif ch in "」』":
            depth = max(depth - 1, 0)
        elif ch in "。！？!?" and depth == 1:
            rest = sentence[i + 1:]
            # 바로 닫는 따옴표가 오면 대사의 끝이라 나누지 않는다 (닫는 따옴표와 함께 둔다).
            if rest and rest[0] not in "」』。！？!?…―":
                pieces.append(current)
                current = ""
    if current:
        pieces.append(current)
    return [p for p in pieces if p.strip()]


def aozora_sentences(paragraph: str) -> list:
    """문장으로 나누고, 따옴표가 여러 줄에 걸쳐 「」」나 「！」만 남은 조각은 앞 문장에 붙인다.
    200자를 넘는 대사는 대사 안의 문장 끝에서 더 나눈다 (`split_long_quote`)."""
    result = []
    for sentence in split_sentences(paragraph):
        if result and not sentence.strip("」』）)。！？!?…―"):
            result[-1] += sentence
        else:
            result.append(sentence)
    return [{"text": piece} for s in result for piece in split_long_quote(s)]


def aozora_chapters(text: str, title: str) -> list:
    lines = text.replace("\r\n", "\n").split("\n")
    rules = [i for i, line in enumerate(lines) if line.startswith("-----")]
    if len(rules) >= 2:
        lines = lines[rules[1] + 1:]
    for i, line in enumerate(lines):
        if line.startswith("底本："):
            lines = lines[:i]
            break
    chapters = []
    chapter = {"title": title, "paragraphs": []}
    from_heading = False  # 지금 장 제목이 見出し에서 왔는지 (본문 없이 見出し가 이어지면 제목을 합친다)
    pending = ""  # 「、」로 끝난 줄은 다음 줄과 한 문단으로 잇는다 (원문 줄바꿈이 문장 중간에 있는 작품)
    for raw in lines:
        heading = HEADING.search(raw)
        body = GAIJI.sub(gaiji_char, raw)
        body = body.replace("※", "")
        body = NOTE.sub("", body)
        body = re.sub(r"《[^》]*》", "", body).replace("｜", "")
        body = re.sub(r"〔([^〕]*)〕", accent_text, body)
        body = body.strip().strip("　")
        heading_title = heading.group(1) if heading else None
        if not heading_title and not pending and raw[:1] in "　 " and BARE_NUMBER.fullmatch(body):
            heading_title = body
        if heading_title:
            heading_title = GAIJI.sub(gaiji_char, heading_title)
            if chapter["paragraphs"]:
                chapters.append(chapter)
            elif from_heading:
                heading_title = f"{chapter['title']}　{heading_title}"
            chapter = {"title": heading_title, "paragraphs": []}
            from_heading = True
            continue
        if not body:
            continue
        body = pending + body
        if body.endswith("、"):
            pending = body
            continue
        pending = ""
        sentences = aozora_sentences(body)
        if sentences:
            chapter["paragraphs"].append({"sentences": sentences})
    if pending:
        chapter["paragraphs"].append({"sentences": aozora_sentences(pending)})
    if chapter["paragraphs"]:
        chapters.append(chapter)
    return chapters


def fetch_aozora(entry: dict) -> str:
    card_url = entry["card"]
    with urllib.request.urlopen(card_url, timeout=30) as response:
        raw = response.read()
    try:
        page = raw.decode("utf-8")
    except UnicodeDecodeError:
        page = raw.decode("cp932")
    if entry["title"] not in page:
        sys.exit(f"{entry['id']}: 카드 페이지에 제목 「{entry['title']}」이 없어요 ({card_url})")
    if "新字新仮名" not in page:
        sys.exit(f"{entry['id']}: 新字新仮名 판이 아니에요 ({card_url})")
    if "著作権存続" in page:
        sys.exit(f"{entry['id']}: 저작권이 남아 있는 작품이에요 ({card_url})")
    match = re.search(r'href="(\./files/[^"]+\.zip)"', page)
    if not match:
        sys.exit(f"{entry['id']}: 텍스트 zip 링크를 찾지 못했어요 ({card_url})")
    zip_url = urllib.request.urljoin(card_url, match.group(1))
    with urllib.request.urlopen(zip_url, timeout=60) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    name = next(n for n in archive.namelist() if n.endswith(".txt"))
    text = archive.read(name).decode("cp932")
    print(f"  받음: {zip_url}")
    return text


# ── 만들기 ────────────────────────────────────────────────────────────────────

def write_book(book: dict) -> tuple[Path, bytes]:
    data = (json.dumps(book, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    path = BOOKS / f"{book['id']}.json"
    path.write_bytes(data)
    return path, data


def make_book(meta: dict, chapters: list, author_label: str) -> dict:
    level = meta["level"]
    return {
        "formatVersion": 2,
        "language": "ja",
        "id": meta["id"],
        "title": meta["title"],
        "subtitle": meta.get("subtitle"),
        "author": author_label,
        "level": f"{LEVEL_NAMES[level]} · {meta['jlpt']}" if meta.get("jlpt") else LEVEL_NAMES[level],
        "summary": meta.get("summary"),
        "chapters": chapters,
        "glossary": [],
    }


def catalog_entry(meta: dict, book: dict, data: bytes, source: str) -> dict:
    characters = sum(len(s["text"]) for c in book["chapters"] for p in c["paragraphs"] for s in p["sentences"])
    entry = {
        "id": meta["id"],
        "title": meta["title"],
        "subtitle": meta.get("subtitle"),
        "author": meta.get("author"),
        "level": meta["level"],
        "jlpt": meta.get("jlpt"),
        "characterCount": characters,
        "summary": meta.get("summary"),
        "source": source,
        "path": f"books/{meta['id']}.json",
        "sizeBytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    return {k: v for k, v in entry.items() if v is not None}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fetch", action="store_true", help="캐시에 없는 아오조라 원문을 받는다")
    args = parser.parse_args()

    BOOKS.mkdir(exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    entries, written = [], set()

    for path in sorted((SOURCES / "original").glob("*.txt")):
        meta, chapters = read_original(path)
        book = make_book(meta, chapters, meta.get("author", "카키"))
        _, data = write_book(book)
        written.add(book["id"])
        entries.append(catalog_entry(meta, book, data, "카키 오리지널"))

    for meta in json.loads((SOURCES / "aozora.json").read_text(encoding="utf-8")):
        cached = CACHE / f"{meta['id']}.txt"
        if not cached.exists():
            if not args.fetch:
                print(f"  건너뜀 (원문 없음, --fetch로 받기): {meta['id']}")
                continue
            cached.write_text(fetch_aozora(meta), encoding="utf-8")
        chapters = aozora_chapters(cached.read_text(encoding="utf-8"), meta["title"])
        book = make_book(meta, chapters, f"{meta['author']} (아오조라 문고)")
        _, data = write_book(book)
        written.add(book["id"])
        entries.append(catalog_entry(meta, book, data, "아오조라 문고 (저작권 만료)"))

    for stale in BOOKS.glob("*.json"):
        if stale.stem not in written:
            stale.unlink()

    entries.sort(key=lambda e: (LEVEL_ORDER.index(e["level"]), e["characterCount"]))
    catalog = {"formatVersion": 1, "levelNotes": LEVEL_NOTES, "books": entries}
    (ROOT / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    counts = {LEVEL_NAMES[l]: sum(e["level"] == l for e in entries) for l in LEVEL_ORDER}
    print(f"catalog.json: {len(entries)}권 {counts}")


if __name__ == "__main__":
    main()
