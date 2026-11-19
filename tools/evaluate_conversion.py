"""AI 변환 결과를 샘플(정답) 대본과 비교해 정확도를 측정한다.

사용법 (프로젝트 폴더에서):
    python -m tools.evaluate_conversion <변환결과 job JSON> <샘플 대본 XLSX>
예:
    python -m tools.evaluate_conversion data/uploads/3/conversion/job1.json \\
        "docs/samples/샘플_나혼자만레벨업_1권_261003율아.xlsx"

측정 항목
- 화자: 정답과 맞춰진 대사/속마음 행 중 확정(배역 확정) 비율과 확정 정확도, 추정("이름?") 정확도
- 확신도 구간별 실제 정확도 (AI가 매긴 확신도가 믿을 만한지)
- (임시 호칭=실명) 샘플 대본은 뒤에서 밝혀진 실명을 쓰므로(가이드 1.2), AI가 쓴 임시 호칭 "김 씨"를
  성이 같은 실명 "김상식"과 같은 사람으로 본 정확도도 함께 보여 준다. 모델 비교는 이 값으로 한다.
- 회상 행 일치율, 효과음(E) 행 수
"""
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.script import SPEAKER_TYPES, LineType, Script, Special  # noqa: E402


def norm(t: str | None) -> str:
    t = re.sub(r"^\((속|MF)\)\s*", "", t or "")
    return re.sub(r"[\s“”\"‘’'.…,!?~\-<>]", "", t)


def load_sample(path: Path) -> dict[str, list[list]]:
    """샘플 대본: 화 제목 → [배역, 씬, 대사, 배경색 테마] 행 목록."""
    ws = load_workbook(path).worksheets[0]
    episodes: dict[str, list[list]] = {}
    current = None
    for row in ws.iter_rows(min_row=2, max_col=4):
        a, b, c, d = (cell.value for cell in row)
        if a is None and b and b != "배역":
            current = episodes.setdefault(str(b).strip(), [])
            continue
        if a is None or current is None:
            continue
        fill = row[3].fill
        theme = (fill.fgColor.theme, round(fill.fgColor.tint, 2)) if fill.fill_type and fill.fgColor.type == "theme" else None
        current.append([b, c, d, theme])
    for rows in episodes.values():  # 병합된 배역 셀 채우기
        last = None
        for r in rows:
            if r[0] is None and r[2] and last:
                r[0] = last
            if r[0]:
                last = r[0]
    return episodes


def same_speaker(predicted: str, gold: str) -> bool:
    p, g = predicted.rstrip("?").replace(" ", ""), str(gold).rstrip("?").replace(" ", "")
    return p == g


_PLACEHOLDER = re.compile(r"^([가-힣])\s*씨$")


def same_person(predicted: str, gold: str) -> bool:
    """임시 호칭("김 씨")과 나중에 밝혀진 실명("김상식")을 같은 사람으로 본다. (성이 같을 때만)"""
    if same_speaker(predicted, gold):
        return True
    m = _PLACEHOLDER.match(predicted.rstrip("?").strip())
    g = str(gold).rstrip("?").replace(" ", "")
    return bool(m) and len(g) >= 2 and g.startswith(m.group(1)) and not _PLACEHOLDER.match(g)


def evaluate(result_path: Path, sample_path: Path) -> dict:
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    script = Script.from_dict(payload["script"])
    sample = load_sample(sample_path)

    totals = Counter()
    buckets: dict[str, list[bool]] = defaultdict(list)
    buckets_alias: dict[str, list[bool]] = defaultdict(list)
    errors: list[str] = []
    for ep in script.episodes:
        gold_rows = sample.get(ep.title)
        if gold_rows is None:
            print(f"! 샘플에 없는 화: {ep.title}")
            continue
        gold_norm = [norm(r[2]) for r in gold_rows]
        p = 0
        for line in ep.lines:
            if line.type == LineType.EFFECT:
                totals["effect_pred"] += 1
            if line.type not in SPEAKER_TYPES:
                continue
            key = norm(line.text)
            match = None
            for j in range(p, min(p + 40, len(gold_norm))):
                g = gold_norm[j]
                if g and (g == key or (len(key) > 6 and (key in g or g in key))):
                    match = j
                    break
            if match is None:
                totals["unaligned"] += 1
                continue
            p = match + 1
            gold_speaker, _, _, gold_theme = gold_rows[match]
            totals["aligned"] += 1
            predicted = line.character
            correct = bool(predicted) and same_speaker(predicted, gold_speaker)
            correct_alias = bool(predicted) and same_person(predicted, gold_speaker)
            if predicted and not line.speaker_uncertain:
                totals["confirmed"] += 1
                totals["confirmed_correct"] += correct
                totals["confirmed_correct_alias"] += correct_alias
                if not correct_alias and len(errors) < 30:
                    errors.append(f"[{ep.title}] 예측={predicted} 정답={gold_speaker} | {line.text[:40]}")
            elif predicted:
                totals["guessed"] += 1
                totals["guessed_correct"] += correct
                totals["guessed_correct_alias"] += correct_alias
            else:
                totals["unknown"] += 1
            if line.speaker_confidence is not None and predicted:
                c = line.speaker_confidence
                bucket = "0.9~1.0" if c >= 0.9 else "0.8~0.9" if c >= 0.8 else "0.6~0.8" if c >= 0.6 else "~0.6"
                buckets[bucket].append(correct)
                buckets_alias[bucket].append(correct_alias)
            gold_flash = gold_theme == (0, -0.15)
            pred_flash = line.special == Special.FLASHBACK
            totals["flash_gold"] += gold_flash
            totals["flash_pred"] += pred_flash
            totals["flash_both"] += gold_flash and pred_flash
        totals["effect_gold"] += sum(1 for r in gold_rows if r[0] == "E")

    def pct(a, b):
        return f"{a / b:.1%}" if b else "-"

    report = {
        "정렬된 화자 행": totals["aligned"],
        "정렬 실패 행": totals["unaligned"],
        "확정 비율 (≥기준)": pct(totals["confirmed"], totals["aligned"]),
        "확정 정확도": pct(totals["confirmed_correct"], totals["confirmed"]),
        "추정(이름?) 비율": pct(totals["guessed"], totals["aligned"]),
        "추정 정확도": pct(totals["guessed_correct"], totals["guessed"]),
        "미상(?) 비율": pct(totals["unknown"], totals["aligned"]),
        "확신도 구간별 정확도": {k: f"{pct(sum(v), len(v))} ({len(v)}행)" for k, v in sorted(buckets.items())},
        "확정 정확도 (임시 호칭=실명)": pct(totals["confirmed_correct_alias"], totals["confirmed"]),
        "추정 정확도 (임시 호칭=실명)": pct(totals["guessed_correct_alias"], totals["guessed"]),
        "확신도 구간별 정확도 (임시 호칭=실명)": {k: f"{pct(sum(v), len(v))} ({len(v)}행)"
                                         for k, v in sorted(buckets_alias.items())},
        "회상 행 (정답/예측/일치)": f"{totals['flash_gold']}/{totals['flash_pred']}/{totals['flash_both']}",
        "효과음 E 행 (정답/예측)": f"{totals['effect_gold']}/{totals['effect_pred']}",
        "확정 오답 예시 (임시 호칭=실명 기준)": errors,
    }
    return report


def main() -> None:
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    report = evaluate(Path(sys.argv[1]), Path(sys.argv[2]))
    for k, v in report.items():
        if isinstance(v, list):
            print(f"{k}:")
            for e in v:
                print(f"  - {e}")
        else:
            print(f"{k}: {v}")


if __name__ == "__main__":
    main()
