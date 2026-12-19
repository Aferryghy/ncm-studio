from __future__ import annotations

from ncm_studio.language import detect_language


def test_detects_the_five_library_groups():
    assert detect_language("[00:01.00]夜空中最亮的星") == "中文"
    assert detect_language("Hello from the other side") == "英语"
    assert detect_language("君の名前を呼ぶ声が聞こえる") == "日语"
    assert detect_language("너의 목소리가 들려") == "韩语"
    assert detect_language("♪ ♪") == "其他"


def test_main_lyrics_take_priority_and_blank_lyrics_fall_back_to_tags():
    assert detect_language("Hello from the other side", fallback_text="周杰伦") == "英语"
    assert detect_language("", fallback_text="周杰伦") == "中文"
    assert detect_language("   ", fallback_text="Adele") == "英语"
    assert detect_language(None) == "其他"


def test_mixed_script_rules_use_evidence_not_first_character():
    # A Chinese lyric that merely contains an English name remains Chinese.
    assert detect_language("我听着 Bob Dylan 的歌长大") == "中文"
    # Kana is distinctive even when the line also contains Kanji.
    assert detect_language("東京の夜を歩く") == "日语"
    # Hangul wins over a stray English word.
    assert detect_language("내 맘은 love you") == "韩语"
