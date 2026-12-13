# jp-book

일본어 학습 앱 カキ의 「서재」에 들어가는 무료 일본어 책 묶음입니다.
초급·중급·고급으로 나눈 책 목록(`catalog.json`)과 책 파일(`books/<id>.json`)이 있습니다.

## 들어 있는 것

| 수준 | 출처 | 라이선스 |
|---|---|---|
| 초급 | 직접 쓴 짧은 글 (`sources/original`) | CC BY 4.0 |
| 중급·고급 | [青空文庫](https://www.aozora.gr.jp/) 작품 중 저작권이 끝난 新字新仮名 판 | 퍼블릭 도메인 |

아오조라 문고 작품은 「青空文庫収録ファイルの取り扱い規準」에 따라 저작권이 끝난 작품만 씁니다.
원문 입력·교정은 아오조라 문고 자원봉사자들이 했습니다.

## 만들기

```bash
python3 tools/build.py            # 직접 쓴 글 + 캐시에 있는 아오조라 원문으로 books/ 와 catalog.json 을 만든다
python3 tools/build.py --fetch    # 캐시에 없는 아오조라 원문을 받아서 만든다
```

- 새 초급 글: `sources/original/<id>.txt` 를 추가합니다. 머리 `# key: value`, `## 장 제목`, 한 줄에 한 문장(`일본어|한국어`), 빈 줄은 새 문단.
- 새 아오조라 작품: `sources/aozora.json` 에 카드 페이지 주소와 수준을 추가합니다.

## 형식

- `catalog.json`: `formatVersion` 1. 책마다 `id`, `title`, `level`(beginner·intermediate·advanced), `jlpt`, `characterCount`, `path`, `sizeBytes`, `sha256`.
- `books/<id>.json`: 앱의 책 형식 `formatVersion` 2 (장 → 문단 → 문장). 후리가나는 앱이 읽을 때 붙입니다.
