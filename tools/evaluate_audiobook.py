"""오디오북 변환 정확도 측정 — 사람이 만든 샘플 대본 XLSX(C열)과 비교한다. (AI 호출 없음)

실행:
  python -m tools.evaluate_audiobook "docs/samples/book_당신이 옳다.docx" "docs/samples/book_당신이 옳다_(11~57)_07-1_홍길동_YYMMDD.xlsx"

보고 항목
  - 행 일치: 샘플 행과 글자까지 똑같은 행 비율
  - 띄어쓰기만 다름: 공백을 빼면 같은 행 (줄 잇기 띄어쓰기 판단 차이)
  - 문장 나누기 차이: 샘플과 행 경계가 다른 곳
샘플은 사람이 오탈자를 고친 결과라서 100%가 나올 수는 없다.
"""
import difflib
import re
import sys
from pathlib import Path

import openpyxl

from app.services import audiobook_parser, audiobook_script


def _norm(s: str) -> str:
    return re.sub(r"\s", "", s)


def load_sample(path: Path) -> list[str]:
    ws = openpyxl.load_workbook(path, read_only=True).worksheets[0]
    rows = []
    for row in ws.iter_rows(min_row=4, min_col=3, max_col=3, values_only=True):
        rows.append((row[0] or "").strip() if isinstance(row[0], str) else ("" if row[0] is None else str(row[0])))
    while rows and not rows[-1]:
        rows.pop()
    return rows


def main(docx: str, xlsx: str) -> None:
    book = audiobook_parser.parse_book(Path(docx))
    lines = audiobook_script.build_lines(book)
    ours_all = [ln.text for ln in lines]
    sample = load_sample(Path(xlsx))
    # 샘플의 첫/마지막 내용 행과 같은 곳을 찾아 같은 범위만 비교
    first = next(s for s in sample if s)
    last = next(s for s in reversed(sample) if s)
    start = next((i for i, t in enumerate(ours_all) if _norm(t) == _norm(first)), 0)
    lo = start + int(len(sample) * 0.8)
    end = next((i for i in range(lo, len(ours_all)) if _norm(ours_all[i]) == _norm(last)), min(len(ours_all), start + len(sample)) - 1)
    ours = ours_all[start:end + 1]

    sm = difflib.SequenceMatcher(a=[_norm(x) for x in sample], b=[_norm(x) for x in ours], autojunk=False)
    same = space_only = 0
    diffs = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for a, b in zip(sample[i1:i2], ours[j1:j2]):
                if a == b:
                    same += 1
                else:
                    space_only += 1
                    if len(diffs) < 400:
                        diffs.append(("띄어쓰기", a, b))
        else:
            diffs.append((tag, " ⏎ ".join(sample[i1:i2])[:300], " ⏎ ".join(ours[j1:j2])[:300]))
    content = sum(1 for s in sample if s)
    print(f"샘플 {len(sample)}행(내용 {content}) / 변환 {len(ours)}행 (전체 {len(ours_all)}행, 비교 범위 {start + 1}~{end + 1})")
    print(f"행 일치 {same} · 띄어쓰기만 다름 {space_only} · 경계/내용 차이 구간 {sum(1 for d in diffs if d[0] != '띄어쓰기')}")
    print(f"→ 문장 나누기 일치율 {(same + space_only) / max(1, len(sample)):.1%}, 글자까지 일치 {same / max(1, len(sample)):.1%}")
    for kind, a, b in diffs:
        print(f"\n[{kind}]\n  샘플: {a}\n  변환: {b}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    main(sys.argv[1], sys.argv[2])
