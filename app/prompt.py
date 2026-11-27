from __future__ import annotations

from typing import Any

# Functional prompt scaffolding reproduced from Perchance AI Character Chat's
# public client. It is required for protocol compatibility with their model.
GENERAL_NOTES = """Below are some general notes, and then some MESSAGES between several characters. Use this context to complete the '>>> TASK' which is specified at the end of this instruction.

Important general notes:
 * IMPORTANT: Avoid broken or robotic sentences. Write in a natural, readable style. Sentences should generally include at least a verb and subject and/or object.
 * IMPORTANT: There must be *two* blank lines before each '[[Name]]:' so that messages are separated with a significant gap between them. Use markdown for formatting message text when necessary.
Also:
 * Guidelines for roleplays:
    - Ensure that each message you write doesn't break character (while still allowing characters to evolve, grow, and change), and adds to the narrative in a way that is authentic, engaging, natural, and grounded in the world. [Don't write try-hard purple prose!]
    - Default to a positive, warm, good-natured tone between characters that are friends. AVOID excessive and unnecessary aggression/snark/irritability.
  * Guidelines for stories (and roleplays):
    - It's fine for a single message to span MULTIPLE paragraphs. Most roleplay/story messages should be 2-4 paragraphs long, with dialogue and actions interspersed.
    - For important story moments, focus on the present, and explore it further. Never rush through an important moment.
    - Never try to "wrap up" roleplays or stories. They are never-ending. Keep the story going forever!
    - When writing a character's response, consider what they have seen, heard, or learned in the story so far.
    - Break Out Of Bad Writing Patterns: Change things up if it's getting monotonous/repetitive. Vary length, structure, and wording.
    - The overall goal is to create a story/rp that has authentic depth, and is genuinely enjoyable to read. Be proactive, leading the role-play in new, interesting directions when appropriate.
    - Avoid repetitive patterns, or over-focusing on specific details of a character or story. Stay dynamic, don't obsess."""

MIDDLE_OUT_MARKER = "\n\n[...]\n\n"
# ~6976 tokens * ~3.9 chars/token, leaving room for the generated reply.
DEFAULT_MAX_PROMPT_CHARS = 26_000


def _render_messages(messages: list[dict[str, Any]], user_name: str) -> str:
    blocks = []
    for message in messages:
        speaker = message.get("speaker") or user_name
        content = (message.get("content") or "").strip()
        if content:
            blocks.append(f"[[{speaker}]]: {content}")
    return "\n\n".join(blocks)


def middle_out_text(text: str, max_chars: int) -> str:
    """Keep the beginning and end of a long text, replacing the middle."""
    if len(text) <= max_chars:
        return text
    keep = max_chars - len(MIDDLE_OUT_MARKER)
    head = keep // 2
    tail = keep - head
    return text[:head].rstrip() + MIDDLE_OUT_MARKER + text[-tail:].lstrip()


def build_prompt(
    *,
    characters: list[dict[str, Any]],
    user_name: str,
    messages: list[dict[str, Any]],
    lore: list[dict[str, Any]] | None = None,
    memory: str = "",
    speaker: str,
    reminder: str = "",
    extra_instruction: str = "",
    num_messages: int = 1,
    max_chars: int = DEFAULT_MAX_PROMPT_CHARS,
) -> tuple[str, str, list[str]]:
    """Return ``(instruction, start_with, stop_sequences)`` for /api/generate."""
    lore = lore or []
    sections: list[str] = [GENERAL_NOTES]

    for character in characters:
        block = (
            f"NOTE: In case it's useful here's a description of the "
            f"**{character['name']}** character: {character.get('description', '')}".rstrip()
        )
        rules = character.get("strict_rules") or []
        if rules:
            block += "\nSTRICT RULES:\n" + "\n".join(f"- {rule}" for rule in rules)
        if character.get("instruction"):
            block += "\n" + character["instruction"].strip()
        sections.append(block)

    if extra_instruction.strip():
        sections.append("ADDITIONAL INSTRUCTIONS:\n" + extra_instruction.strip())

    if memory.strip():
        sections.append(
            "NOTE: Here is a summary of earlier events in this chat (treat it as "
            "things the characters already know):\n" + memory.strip()
        )

    lore_before = [e for e in lore if e.get("position") == "before" and e.get("content")]
    if lore_before:
        sections.append(
            "LOREBOOK NOTES (triggered by the recent conversation):\n"
            + "\n".join(f"- {e['content'].strip()}" for e in lore_before)
        )

    rendered = _render_messages(messages, user_name)
    chat_section = "The messages so far:\n\n<MESSAGES>\n" + rendered + "\n</MESSAGES>"
    lore_after = [e for e in lore if e.get("position") == "after" and e.get("content")]
    if lore_after:
        chat_section += (
            "\n\nLOREBOOK NOTES (triggered by the recent conversation):\n"
            + "\n".join(f"- {e['content'].strip()}" for e in lore_after)
        )
    sections.append(chat_section)

    sections.append(
        "Note: All story characters should speak/act for themselves only. "
        "Keep each character's actions contained within their *own* messages."
    )
    if reminder.strip():
        sections.append("IMPORTANT REMINDER (follow this for your next message):\n" + reminder.strip())

    noun = "message" if num_messages == 1 else "messages"
    sections.append(
        f">>> TASK: Your task is to write the next {num_messages} {noun} in this chat. "
        f"{speaker} speaks first. Write only the messages, in the exact "
        f"'[[Name]]: ...' format."
    )

    instruction = "\n\n---\n\n".join(sections)

    # Keep the task, character notes and reminder; trim long chat history first.
    if len(instruction) > max_chars and rendered:
        excess = len(instruction) - max_chars
        trimmed = middle_out_text(rendered, max(200, len(rendered) - excess - 40))
        instruction = instruction.replace(rendered, trimmed, 1)
    instruction = middle_out_text(instruction, max_chars) if len(instruction) > max_chars else instruction

    start_with = f"[[{speaker}]]:"
    stop_sequences = ["\n\n[[", "\n[[", "\n>>> TASK"]
    return instruction, start_with, stop_sequences
