from perchance_chat_api.prompt import DEFAULT_MAX_PROMPT_CHARS, build_prompt, middle_out_text


def test_build_prompt_contains_perchance_scaffolding():
    instruction, start_with, stops = build_prompt(
        characters=[
            {
                "name": "Chloe",
                "description": "A friendly assistant",
                "strict_rules": ["Chloe speaks in first person."],
                "instruction": "Be warm and concise.",
            }
        ],
        user_name="Anon",
        messages=[
            {"speaker": "Chloe", "content": "Hi!"},
            {"speaker": "Anon", "content": "Hello there"},
        ],
        memory="They met yesterday.",
        lore=[
            {"content": "Chloe likes tea.", "position": "before"},
            {"content": "The café is on Fifth Street.", "position": "after"},
        ],
        speaker="Chloe",
        reminder="Mention the meeting.",
        num_messages=2,
    )

    assert instruction.startswith("Below are some general notes")
    assert "**Chloe** character: A friendly assistant" in instruction
    assert "STRICT RULES:\n- Chloe speaks in first person." in instruction
    assert "Be warm and concise." in instruction
    assert "things the characters already know" in instruction
    assert "Chloe likes tea." in instruction
    assert "The café is on Fifth Street." in instruction
    assert "<MESSAGES>\n[[Chloe]]: Hi!\n\n[[Anon]]: Hello there\n</MESSAGES>" in instruction
    assert "IMPORTANT REMINDER" in instruction
    assert "write the next 2 messages" in instruction
    assert "Chloe speaks first." in instruction
    assert start_with == "[[Chloe]]:"
    assert stops == ["\n\n[[", "\n[[", "\n>>> TASK"]


def test_build_prompt_trims_long_history():
    long_history = [{"speaker": "Anon", "content": "x" * 2000}]
    instruction, _, _ = build_prompt(
        characters=[{"name": "Bot", "description": "A bot", "strict_rules": []}],
        user_name="Anon",
        messages=long_history,
        speaker="Bot",
        max_chars=1000,
    )
    assert len(instruction) <= 1000
    assert "[...]" in instruction
    assert ">>> TASK" in instruction


def test_middle_out_text_keeps_head_and_tail():
    result = middle_out_text("abcdefghij", 6)
    assert result.startswith("ab")
    assert result.endswith("ij")
    assert "[...]" in result
    assert len(result) <= DEFAULT_MAX_PROMPT_CHARS
