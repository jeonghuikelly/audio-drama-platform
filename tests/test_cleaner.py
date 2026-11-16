"""따옴표 정제 / 문단 분리 규칙 테스트 (가이드 3.2, 3.4)."""
from app.services.text_cleaner import (
    is_divider,
    remove_double_quotes,
    split_paragraph,
    thought_line,
)


def kinds(text):
    return [(s.kind, s.text) for s in split_paragraph(text)]


def test_remove_all_double_quotes():
    assert remove_double_quotes("“아오…… 이게 벌써 며칠째냐고!”") == "아오…… 이게 벌써 며칠째냐고!"
    assert remove_double_quotes('"안녕하세요."') == "안녕하세요."


def test_thought_quote_replaced_with_prefix():
    # 가이드 예시: 여는 작은따옴표 → "(속) ", 닫는 작은따옴표 삭제
    assert thought_line("‘설마, 아니겠지? 아닐꺼야..’") == "(속) 설마, 아니겠지? 아닐꺼야.."


def test_emphasis_single_quote_kept():
    # 가이드 예시: 강조용 작은따옴표는 변경 X
    assert kinds("내가 찾던 게 ‘그것’이라면....") == [("narration", "내가 찾던 게 ‘그것’이라면....")]


def test_whole_paragraph_thought():
    assert kinds("‘설마…… 오늘도?’") == [("thought", "설마…… 오늘도?")]


def test_dialogue():
    assert kinds("“어이, 김 씨. 여기야, 여기.”") == [("dialogue", "어이, 김 씨. 여기야, 여기.")]


def test_emphasis_inside_dialogue_kept():
    assert kinds("“내가 찾던 게 ‘그것’이라면….”") == [("dialogue", "내가 찾던 게 ‘그것’이라면….")]


def test_dialogue_mixed_in_narration_is_split():
    result = kinds("그가 말했다. “가자.” 그리고 문을 열었다.")
    assert result == [
        ("narration", "그가 말했다."),
        ("dialogue", "가자."),
        ("narration", "그리고 문을 열었다."),
    ]


def test_thought_mixed_in_narration_is_split():
    result = kinds("진우는 고개를 저었다. ‘말도 안 돼.’")
    assert result == [("narration", "진우는 고개를 저었다."), ("thought", "말도 안 돼.")]


def test_unbalanced_double_quote_removed():
    assert kinds("“아시잖습니까, 쉽지 않은 거.") == [("narration", "아시잖습니까, 쉽지 않은 거.")]


def test_divider():
    assert is_divider("***")
    assert is_divider(" * * * ")
    assert not is_divider("**강조**")
