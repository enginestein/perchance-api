from perchance_chat_api.utils import keyword_hit, parse_generate_stream, parse_generated_messages


def test_parse_generate_stream():
    raw = (
        't:" How"\n'
        't:" are you?"\n'
        'data:{"text":"","final":true,"stopReason":"natural"}\n'
    )
    text, final = parse_generate_stream(raw)
    assert text == " How are you?"
    assert final == {"text": "", "final": True, "stopReason": "natural"}


def test_parse_generate_stream_handles_object_chunks_and_noise():
    raw = 't:{"text":"Hi"}\nnot a chunk\ndata:{broken}\n'
    text, final = parse_generate_stream(raw)
    assert text == "Hi"
    assert final == {}


def test_parse_generated_messages_with_blank_lines():
    text = (
        "[[Chloe]]: First message\n\n\n[[Anon]]: Second message\n"
        "[[Chloe]]: Third message"
    )
    assert parse_generated_messages(text, "Chloe") == [
        ("Chloe", "First message"),
        ("Anon", "Second message"),
        ("Chloe", "Third message"),
    ]


def test_parse_generated_messages_plain_fallback():
    assert parse_generated_messages("Just plain text", "Bot") == [("Bot", "Just plain text")]


def test_keyword_hit_is_case_insensitive():
    assert keyword_hit(["Coffee", " tea "], "I drank some coffee")
    assert not keyword_hit(["coffee"], "I drank tea")
