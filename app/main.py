from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.responses import JSONResponse, StreamingResponse

from . import __version__
from .config import settings
from .db import Database
from .images import GeneratedImage, ImageProvider, make_image_provider
from .models import (
    CharacterCreate,
    CharacterOut,
    CharacterPatch,
    ChatCreate,
    ChatImageRequest,
    ChatOut,
    ChatPatch,
    ChatSettings,
    GenerateRequest,
    GenerateResponse,
    ImageOut,
    ImageRequest,
    LoreCreate,
    LoreOut,
    LorePatch,
    MemorySummarizeRequest,
    MessageBase,
    MessageOut,
)
from .perchance import PerchanceError, PerchanceTextBackend
from .prompt import build_prompt
from .utils import dumps, keyword_hit, loads, new_id, now_iso, parse_generated_messages

DB = Database(settings.db_file)
backend = PerchanceTextBackend(settings)
image_provider: ImageProvider = make_image_provider(settings)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await DB.connect()
    try:
        yield
    finally:
        await backend.close()
        await image_provider.close()
        await DB.close()


app = FastAPI(
    title="Perchance Character Chat API",
    description=(
        "Unofficial local REST API for Perchance-style AI character chat. "
        "Text generation runs through Perchance's browser-based endpoint."
    ),
    version=__version__,
    lifespan=lifespan,
)


def require_key(authorization: Optional[str] = Header(default=None)) -> None:
    expected = settings.api_key.strip()
    if not expected:
        return
    if authorization != f"Bearer {expected}":
        raise HTTPException(status_code=401, detail="invalid API key")


def error_response(exc: PerchanceError) -> JSONResponse:
    status = 502
    if exc.status in {"invalid_data", "network_busy", "too_many_requests"}:
        status = 429
    return JSONResponse(status_code=status, content={"detail": str(exc), "code": exc.status})


async def get_character(character_id: str) -> dict[str, Any]:
    row = await DB.fetchone("SELECT * FROM characters WHERE id = ?", (character_id,))
    if row is None:
        raise HTTPException(status_code=404, detail=f"character not found: {character_id}")
    return row


async def get_chat(chat_id: str) -> dict[str, Any]:
    row = await DB.fetchone("SELECT * FROM chats WHERE id = ?", (chat_id,))
    if row is None:
        raise HTTPException(status_code=404, detail=f"chat not found: {chat_id}")
    return row


def serialize_character(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "instruction": row["instruction"],
        "reminder": row["reminder"],
        "greeting": row["greeting"],
        "strict_rules": loads(row["strict_rules"], []),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_chat(row: dict[str, Any], message_count: int = 0) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "character_ids": loads(row["character_ids"], []),
        "user_name": row["user_name"],
        "memory": row["memory"],
        "settings": loads(row["settings"], {}),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "message_count": message_count,
    }


def serialize_image(row: dict[str, Any], include_data: bool = False) -> dict[str, Any]:
    result = {
        "id": row["id"],
        "chat_id": row["chat_id"],
        "prompt": row["prompt"],
        "negative_prompt": row["negative_prompt"],
        "shape": row["shape"],
        "resolution": row["resolution"],
        "seed": row["seed"],
        "file_extension": row["file_extension"],
        "width": row["width"],
        "height": row["height"],
        "provider": row["provider"],
        "download_url": f"/v1/images/{row['id']}/download",
        "created_at": row["created_at"],
    }
    if include_data:
        result["data_url"] = row["data_url"]
    return result


async def add_message(
    chat_id: str,
    role: str,
    content: str,
    speaker: str = "",
    image_id: Optional[str] = None,
) -> dict[str, Any]:
    row = await DB.fetchone(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM messages WHERE chat_id = ?", (chat_id,)
    )
    seq = int(row["next_seq"])
    message_id = new_id("msg_")
    await DB.execute(
        "INSERT INTO messages(id, chat_id, seq, role, speaker, content, image_id, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (message_id, chat_id, seq, role, speaker, content, image_id, now_iso()),
    )
    await DB.execute("UPDATE chats SET updated_at=? WHERE id=?", (now_iso(), chat_id))
    return {
        "id": message_id,
        "seq": seq,
        "role": role,
        "speaker": speaker,
        "content": content,
        "image_id": image_id,
        "created_at": now_iso(),
    }


async def apply_auto_memory(chat_id: str, settings_dict: dict[str, Any]) -> None:
    if not settings_dict.get("auto_memory"):
        return
    every = int(settings_dict.get("auto_memory_every", 20))
    row = await DB.fetchone("SELECT COUNT(*) AS n FROM messages WHERE chat_id=?", (chat_id,))
    count = int(row["n"])
    if count and count % every == 0:
        await summarize_memory(chat_id, max_messages=every, append=True)


async def summarize_memory(chat_id: str, max_messages: int, append: bool) -> str:
    chat = await get_chat(chat_id)
    rows = await DB.fetchall(
        "SELECT role, speaker, content FROM messages WHERE chat_id=? ORDER BY seq DESC LIMIT ?",
        (chat_id, max_messages),
    )
    rows.reverse()
    transcript = "\n".join(
        f"{r['speaker'] or r['role']}: {r['content']}" for r in rows
    ).strip()
    if not transcript:
        return chat["memory"]
    instruction = (
        "Summarize the following chat into a concise, factual third-person memory. "
        "Keep names, important events and established facts. Do not add new events. "
        "Reply with the summary only.\n\n" + transcript
    )
    summary = await backend.generate(
        instruction, "", [], generator_name="ai-character-chat"
    )
    summary = " ".join(summary.split()).strip()
    if not summary:
        return chat["memory"]
    memory = (chat["memory"] + "\n" + summary).strip() if append else summary
    await DB.execute("UPDATE chats SET memory=?, updated_at=? WHERE id=?", (memory, now_iso(), chat_id))
    return memory


async def select_lore(chat: dict[str, Any], max_entries: int, recent_text: str) -> list[dict[str, Any]]:
    if max_entries <= 0:
        return []
    ids = loads(chat["character_ids"], [])
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = await DB.fetchall(
        f"SELECT * FROM lorebook WHERE enabled=1 AND character_id IN ({placeholders}) "
        f"ORDER BY priority DESC, rowid ASC",
        ids,
    )
    matched = []
    for row in rows:
        if keyword_hit(loads(row["keys"], []), recent_text):
            matched.append(
                {
                    "id": row["id"],
                    "content": row["content"],
                    "position": row["position"],
                    "priority": row["priority"],
                }
            )
        if len(matched) >= max_entries:
            break
    return matched


async def resolve_speaker(
    chat: dict[str, Any], requested: Optional[str], characters: list[dict[str, Any]]
) -> str:
    if requested:
        return requested
    saved = loads(chat["settings"], {}).get("speaker")
    if saved:
        return str(saved)
    if characters:
        return characters[0]["name"]
    return chat["user_name"]


@app.get("/v1/health")
async def health(_: None = Depends(require_key)) -> dict[str, Any]:
    return {
        "status": "ok",
        "version": __version__,
        "image_provider": settings.image_provider,
        "backend": await backend.health(),
    }


# ---------------------------------------------------------------------------
# Characters
# ---------------------------------------------------------------------------


@app.post("/v1/characters", response_model=CharacterOut, status_code=201)
async def create_character(
    body: CharacterCreate, _: None = Depends(require_key)
) -> dict[str, Any]:
    character_id = new_id("char_")
    timestamp = now_iso()
    await DB.execute(
        "INSERT INTO characters(id,name,description,instruction,reminder,greeting,strict_rules,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (
            character_id, body.name, body.description, body.instruction, body.reminder,
            body.greeting, dumps(body.strict_rules), timestamp, timestamp,
        ),
    )
    return serialize_character(await get_character(character_id))


@app.get("/v1/characters", response_model=list[CharacterOut])
async def list_characters(_: None = Depends(require_key)) -> list[dict[str, Any]]:
    rows = await DB.fetchall("SELECT * FROM characters ORDER BY created_at DESC")
    return [serialize_character(row) for row in rows]


@app.get("/v1/characters/{character_id}", response_model=CharacterOut)
async def read_character(character_id: str, _: None = Depends(require_key)) -> dict[str, Any]:
    return serialize_character(await get_character(character_id))


@app.patch("/v1/characters/{character_id}", response_model=CharacterOut)
async def patch_character(
    character_id: str, body: CharacterPatch, _: None = Depends(require_key)
) -> dict[str, Any]:
    await get_character(character_id)
    fields = body.model_dump(exclude_unset=True)
    if not fields:
        return serialize_character(await get_character(character_id))
    if "strict_rules" in fields:
        fields["strict_rules"] = dumps(fields["strict_rules"])
    assignments = ", ".join(f"{key}=?" for key in fields)
    await DB.execute(
        f"UPDATE characters SET {assignments}, updated_at=? WHERE id=?",
        (*fields.values(), now_iso(), character_id),
    )
    return serialize_character(await get_character(character_id))


@app.delete("/v1/characters/{character_id}", status_code=204)
async def delete_character(character_id: str, _: None = Depends(require_key)) -> Response:
    await get_character(character_id)
    await DB.execute("DELETE FROM characters WHERE id=?", (character_id,))
    return Response(status_code=204)


@app.post("/v1/characters/{character_id}/lore", response_model=LoreOut, status_code=201)
async def create_lore(
    character_id: str, body: LoreCreate, _: None = Depends(require_key)
) -> dict[str, Any]:
    await get_character(character_id)
    lore_id = new_id("lore_")
    await DB.execute(
        "INSERT INTO lorebook(id,character_id,keys,content,comment,position,priority,enabled) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (
            lore_id, character_id, dumps(body.keys), body.content, body.comment,
            body.position, body.priority, int(body.enabled),
        ),
    )
    row = await DB.fetchone("SELECT * FROM lorebook WHERE id=?", (lore_id,))
    assert row is not None
    return {
        "id": row["id"], "character_id": row["character_id"], "keys": loads(row["keys"], []),
        "content": row["content"], "comment": row["comment"], "position": row["position"],
        "priority": row["priority"], "enabled": bool(row["enabled"]),
    }


@app.get("/v1/characters/{character_id}/lore", response_model=list[LoreOut])
async def list_lore(character_id: str, _: None = Depends(require_key)) -> list[dict[str, Any]]:
    await get_character(character_id)
    rows = await DB.fetchall("SELECT * FROM lorebook WHERE character_id=? ORDER BY priority DESC", (character_id,))
    return [
        {
            "id": r["id"], "character_id": r["character_id"], "keys": loads(r["keys"], []),
            "content": r["content"], "comment": r["comment"], "position": r["position"],
            "priority": r["priority"], "enabled": bool(r["enabled"]),
        }
        for r in rows
    ]


@app.patch("/v1/lore/{lore_id}", response_model=LoreOut)
async def patch_lore(lore_id: str, body: LorePatch, _: None = Depends(require_key)) -> dict[str, Any]:
    existing = await DB.fetchone("SELECT * FROM lorebook WHERE id=?", (lore_id,))
    if existing is None:
        raise HTTPException(status_code=404, detail="lore entry not found")
    fields = body.model_dump(exclude_unset=True)
    if "keys" in fields:
        fields["keys"] = dumps(fields["keys"])
    if "enabled" in fields:
        fields["enabled"] = int(fields["enabled"])
    if fields:
        assignments = ", ".join(f"{key}=?" for key in fields)
        await DB.execute(f"UPDATE lorebook SET {assignments} WHERE id=?", (*fields.values(), lore_id))
    row = await DB.fetchone("SELECT * FROM lorebook WHERE id=?", (lore_id,))
    assert row is not None
    return {
        "id": row["id"], "character_id": row["character_id"], "keys": loads(row["keys"], []),
        "content": row["content"], "comment": row["comment"], "position": row["position"],
        "priority": row["priority"], "enabled": bool(row["enabled"]),
    }


@app.delete("/v1/lore/{lore_id}", status_code=204)
async def delete_lore(lore_id: str, _: None = Depends(require_key)) -> Response:
    await DB.execute("DELETE FROM lorebook WHERE id=?", (lore_id,))
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Chats
# ---------------------------------------------------------------------------


@app.post("/v1/chats", response_model=ChatOut, status_code=201)
async def create_chat(body: ChatCreate, _: None = Depends(require_key)) -> dict[str, Any]:
    for character_id in body.character_ids:
        await get_character(character_id)
    chat_id = new_id("chat_")
    timestamp = now_iso()
    await DB.execute(
        "INSERT INTO chats(id,title,character_ids,user_name,memory,settings,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (
            chat_id, body.title, dumps(body.character_ids), body.user_name, body.memory,
            dumps(body.settings.model_dump()), timestamp, timestamp,
        ),
    )
    if body.include_greetings:
        for character_id in body.character_ids:
            character = await get_character(character_id)
            if character["greeting"]:
                await add_message(
                    chat_id, "assistant", character["greeting"], character["name"]
                )
    row = await get_chat(chat_id)
    count = await DB.fetchone("SELECT COUNT(*) AS n FROM messages WHERE chat_id=?", (chat_id,))
    return serialize_chat(row, int(count["n"]))


@app.get("/v1/chats", response_model=list[ChatOut])
async def list_chats(_: None = Depends(require_key)) -> list[dict[str, Any]]:
    rows = await DB.fetchall(
        "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.chat_id=c.id) AS msg_count "
        "FROM chats c ORDER BY c.updated_at DESC"
    )
    return [serialize_chat(row, int(row["msg_count"])) for row in rows]


@app.get("/v1/chats/{chat_id}", response_model=ChatOut)
async def read_chat(chat_id: str, _: None = Depends(require_key)) -> dict[str, Any]:
    row = await get_chat(chat_id)
    count = await DB.fetchone("SELECT COUNT(*) AS n FROM messages WHERE chat_id=?", (chat_id,))
    return serialize_chat(row, int(count["n"]))


@app.patch("/v1/chats/{chat_id}", response_model=ChatOut)
async def patch_chat(chat_id: str, body: ChatPatch, _: None = Depends(require_key)) -> dict[str, Any]:
    await get_chat(chat_id)
    fields = body.model_dump(exclude_unset=True)
    if "character_ids" in fields:
        for character_id in fields["character_ids"]:
            await get_character(character_id)
        fields["character_ids"] = dumps(fields["character_ids"])
    if "settings" in fields and fields["settings"] is not None:
        fields["settings"] = dumps(fields["settings"])
    if fields:
        assignments = ", ".join(f"{key}=?" for key in fields)
        await DB.execute(
            f"UPDATE chats SET {assignments}, updated_at=? WHERE id=?",
            (*fields.values(), now_iso(), chat_id),
        )
    return await read_chat(chat_id, _)


@app.delete("/v1/chats/{chat_id}", status_code=204)
async def delete_chat(chat_id: str, _: None = Depends(require_key)) -> Response:
    await get_chat(chat_id)
    await DB.execute("DELETE FROM chats WHERE id=?", (chat_id,))
    return Response(status_code=204)


@app.get("/v1/chats/{chat_id}/messages", response_model=list[MessageOut])
async def list_messages(
    chat_id: str, limit: int = Query(default=200, ge=1, le=2000), _: None = Depends(require_key)
) -> list[dict[str, Any]]:
    await get_chat(chat_id)
    rows = await DB.fetchall(
        "SELECT * FROM (SELECT * FROM messages WHERE chat_id=? ORDER BY seq DESC LIMIT ?) "
        "ORDER BY seq ASC",
        (chat_id, limit),
    )
    return [dict(row) for row in rows]


@app.post("/v1/chats/{chat_id}/messages", response_model=MessageOut, status_code=201)
async def add_chat_message(
    chat_id: str, body: MessageBase, _: None = Depends(require_key)
) -> dict[str, Any]:
    await get_chat(chat_id)
    speaker = body.speaker or ("" if body.role != "user" else (await get_chat(chat_id))["user_name"])
    return await add_message(chat_id, body.role, body.content, speaker)


@app.put("/v1/chats/{chat_id}/memory", response_model=ChatOut)
async def set_memory(chat_id: str, memory: str, _: None = Depends(require_key)) -> dict[str, Any]:
    await get_chat(chat_id)
    await DB.execute("UPDATE chats SET memory=?, updated_at=? WHERE id=?", (memory, now_iso(), chat_id))
    return await read_chat(chat_id, _)


@app.post("/v1/chats/{chat_id}/memory/summarize", response_model=ChatOut)
async def summarize_chat_memory(
    chat_id: str, body: MemorySummarizeRequest, _: None = Depends(require_key)
) -> dict[str, Any]:
    await get_chat(chat_id)
    try:
        await summarize_memory(chat_id, body.max_messages, body.append)
    except PerchanceError as exc:
        return error_response(exc)
    return await read_chat(chat_id, _)


async def prepare_generation(
    chat_id: str, body: GenerateRequest
) -> tuple[dict[str, Any], list[dict[str, Any]], str, str, list[str], int, str]:
    chat = await get_chat(chat_id)
    settings_dict = ChatSettings.model_validate(loads(chat["settings"], {}))
    settings_dict = settings_dict.model_dump()
    characters = []
    for character_id in loads(chat["character_ids"], []):
        characters.append(serialize_character(await get_character(character_id)))

    speaker = await resolve_speaker(chat, body.speaker or settings_dict.get("speaker"), characters)
    num_messages = body.num_messages or int(settings_dict.get("num_messages", 1))
    max_context = int(settings_dict.get("max_context_messages", 40))
    rows = await DB.fetchall(
        "SELECT * FROM (SELECT * FROM messages WHERE chat_id=? ORDER BY seq DESC LIMIT ?) "
        "ORDER BY seq ASC",
        (chat_id, max_context),
    )
    include_memory = body.include_memory if body.include_memory is not None else settings_dict.get("include_memory", True)
    include_lore = body.include_lore if body.include_lore is not None else settings_dict.get("include_lore", True)
    recent_text = "\n".join((r["speaker"] or r["role"]) + ": " + r["content"] for r in rows[-10:])
    lore = await select_lore(chat, int(settings_dict.get("top_n_lore", 6)) if include_lore else 0, recent_text)
    reminder = body.reminder_override
    if reminder is None:
        reminder = next(
            (c["reminder"] for c in characters if c["name"] == speaker and c["reminder"]), ""
        )
    instruction, start_with, stop_sequences = build_prompt(
        characters=characters,
        user_name=chat["user_name"],
        messages=rows,
        lore=lore,
        memory=chat["memory"] if include_memory else "",
        speaker=speaker,
        reminder=reminder or "",
        extra_instruction=body.extra_instruction,
        num_messages=num_messages,
    )
    return chat, rows, instruction, start_with, stop_sequences, num_messages, speaker


@app.post("/v1/chats/{chat_id}/generate", response_model=GenerateResponse)
async def generate_chat(chat_id: str, body: GenerateRequest, _: None = Depends(require_key)) -> Any:
    await get_chat(chat_id)
    (
        chat, _, instruction, start_with, stop_sequences, num_messages, speaker
    ) = await prepare_generation(chat_id, body)
    try:
        raw = await backend.generate(instruction, start_with, stop_sequences)
    except PerchanceError as exc:
        return error_response(exc)
    parsed = parse_generated_messages(raw, speaker)
    if not parsed:
        parsed = [(speaker, raw.strip())]
    saved = []
    for name, content in parsed[:num_messages]:
        saved.append(await add_message(chat_id, "assistant", content, name))
    await apply_auto_memory(chat_id, loads(chat["settings"], {}))
    return GenerateResponse(
        chat_id=chat_id,
        messages=saved,
        raw_text=raw,
        prompt_chars=len(instruction),
    )


@app.post("/v1/chats/{chat_id}/generate/stream")
async def generate_chat_stream(chat_id: str, body: GenerateRequest, _: None = Depends(require_key)) -> Any:
    await get_chat(chat_id)
    (
        chat, _, instruction, start_with, stop_sequences, num_messages, speaker
    ) = await prepare_generation(chat_id, body)

    async def event_stream():
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

        async def sink(text: str) -> None:
            await queue.put("data: " + dumps({"type": "token", "text": text}) + "\n\n")

        async def run() -> None:
            try:
                raw = await backend.generate(instruction, start_with, stop_sequences, on_chunk=sink)
                parsed = parse_generated_messages(raw, speaker)
                if not parsed:
                    parsed = [(speaker, raw.strip())]
                saved = []
                for name, content in parsed[:num_messages]:
                    saved.append(await add_message(chat_id, "assistant", content, name))
                await apply_auto_memory(chat_id, loads(chat["settings"], {}))
                await queue.put(
                    "data: " + dumps({
                        "type": "done", "raw_text": raw,
                        "messages": saved, "prompt_chars": len(instruction),
                    }) + "\n\n"
                )
            except PerchanceError as exc:
                await queue.put(
                    "data: " + dumps({"type": "error", "detail": str(exc), "code": exc.status}) + "\n\n"
                )
            except Exception as exc:  # pragma: no cover - defensive
                await queue.put("data: " + dumps({"type": "error", "detail": str(exc)}) + "\n\n")
            finally:
                await queue.put(None)

        task = asyncio.create_task(run())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        event_stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


async def store_image(
    image: GeneratedImage, prompt: str, negative_prompt: str,
    shape: str, seed: int, chat_id: Optional[str] = None,
) -> dict[str, Any]:
    image_id = new_id("img_")
    width, height = image.width, image.height
    resolution = f"{width}x{height}" if width and height else {
        "square": "768x768", "portrait": "512x768", "landscape": "768x512"
    }.get(shape, "768x768")
    await DB.execute(
        "INSERT INTO images(id,chat_id,prompt,negative_prompt,shape,resolution,seed,file_extension,width,height,data_url,provider,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            image_id, chat_id, prompt, negative_prompt, shape, resolution, seed,
            image.file_extension, width, height, image.data_url, image.provider, now_iso(),
        ),
    )
    row = await DB.fetchone("SELECT * FROM images WHERE id=?", (image_id,))
    assert row is not None
    return row


@app.post("/v1/images", response_model=ImageOut, status_code=201)
async def generate_image(body: ImageRequest, _: None = Depends(require_key)) -> Any:
    try:
        image = await image_provider.generate(
            body.prompt, body.negative_prompt, body.shape, body.seed,
            body.guidance_scale, body.style,
        )
    except PerchanceError as exc:
        return error_response(exc)
    except Exception as exc:
        return JSONResponse(status_code=502, content={"detail": f"image generation failed: {exc}"})
    row = await store_image(
        image, body.prompt, body.negative_prompt, body.shape, body.seed
    )
    return serialize_image(row, include_data=True)


@app.post("/v1/chats/{chat_id}/images", response_model=ImageOut, status_code=201)
async def generate_chat_image(
    chat_id: str, body: ChatImageRequest, _: None = Depends(require_key)
) -> Any:
    chat = await get_chat(chat_id)
    try:
        image = await image_provider.generate(
            body.prompt, body.negative_prompt, body.shape, body.seed,
            body.guidance_scale, body.style,
        )
    except PerchanceError as exc:
        return error_response(exc)
    except Exception as exc:
        return JSONResponse(status_code=502, content={"detail": f"image generation failed: {exc}"})
    row = await store_image(
        image, body.prompt, body.negative_prompt, body.shape, body.seed, chat_id
    )
    if body.as_message:
        characters = [
            serialize_character(await get_character(cid))
            for cid in loads(chat["character_ids"], [])
        ]
        speaker = body.speaker or (characters[0]["name"] if characters else chat["user_name"])
        content = f"![generated image]({serialize_image(row)['download_url']})\n\n{body.prompt}"
        await add_message(chat_id, "assistant", content, speaker, row["id"])
    return serialize_image(row, include_data=True)


@app.get("/v1/images", response_model=list[ImageOut])
async def list_images(
    chat_id: Optional[str] = None, limit: int = Query(default=50, ge=1, le=500),
    _: None = Depends(require_key),
) -> list[dict[str, Any]]:
    if chat_id:
        rows = await DB.fetchall(
            "SELECT * FROM (SELECT * FROM images WHERE chat_id=? ORDER BY created_at DESC LIMIT ?) ORDER BY created_at ASC",
            (chat_id, limit),
        )
    else:
        rows = await DB.fetchall(
            "SELECT * FROM (SELECT * FROM images ORDER BY created_at DESC LIMIT ?) ORDER BY created_at ASC",
            (limit,),
        )
    return [serialize_image(row) for row in rows]


@app.get("/v1/images/{image_id}")
async def read_image(image_id: str, _: None = Depends(require_key)) -> dict[str, Any]:
    row = await DB.fetchone("SELECT * FROM images WHERE id=?", (image_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="image not found")
    return serialize_image(row, include_data=True)


@app.get("/v1/images/{image_id}/download")
async def download_image(image_id: str, _: None = Depends(require_key)) -> Response:
    row = await DB.fetchone("SELECT * FROM images WHERE id=?", (image_id,))
    if row is None:
        raise HTTPException(status_code=404, detail="image not found")
    data_url = row["data_url"] or ""
    if "," not in data_url:
        raise HTTPException(status_code=404, detail="image data is missing")
    header, encoded = data_url.split(",", 1)
    mime = header.replace("data:", "").split(";")[0] or "image/png"
    import base64
    return Response(content=base64.b64decode(encoded), media_type=mime)
