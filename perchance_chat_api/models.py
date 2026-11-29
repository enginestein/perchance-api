from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class CharacterBase(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    instruction: str = ""
    reminder: str = ""
    greeting: str = ""
    strict_rules: list[str] = Field(default_factory=list)


class CharacterCreate(CharacterBase):
    pass


class CharacterPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = None
    instruction: Optional[str] = None
    reminder: Optional[str] = None
    greeting: Optional[str] = None
    strict_rules: Optional[list[str]] = None


class CharacterOut(CharacterBase):
    id: str
    created_at: str
    updated_at: str


class LoreCreate(BaseModel):
    keys: list[str] = Field(default_factory=list)
    content: str = ""
    comment: str = ""
    position: Literal["before", "after"] = "before"
    priority: int = 0
    enabled: bool = True


class LorePatch(BaseModel):
    keys: Optional[list[str]] = None
    content: Optional[str] = None
    comment: Optional[str] = None
    position: Optional[Literal["before", "after"]] = None
    priority: Optional[int] = None
    enabled: Optional[bool] = None


class LoreOut(LoreCreate):
    id: str
    character_id: str


class ChatSettings(BaseModel):
    num_messages: int = Field(default=1, ge=1, le=5)
    speaker: Optional[str] = None
    max_context_messages: int = Field(default=40, ge=2, le=200)
    top_n_lore: int = Field(default=6, ge=0, le=50)
    include_memory: bool = True
    include_lore: bool = True
    auto_memory: bool = False
    auto_memory_every: int = Field(default=20, ge=2, le=200)


class ChatCreate(BaseModel):
    title: str = ""
    character_ids: list[str] = Field(min_length=1)
    user_name: str = "Anon"
    memory: str = ""
    settings: ChatSettings = Field(default_factory=ChatSettings)
    include_greetings: bool = True


class ChatPatch(BaseModel):
    title: Optional[str] = None
    character_ids: Optional[list[str]] = Field(default=None, min_length=1)
    user_name: Optional[str] = None
    memory: Optional[str] = None
    settings: Optional[ChatSettings] = None


class ChatOut(BaseModel):
    id: str
    title: str
    character_ids: list[str]
    user_name: str
    memory: str
    settings: dict[str, Any]
    created_at: str
    updated_at: str
    message_count: int = 0


class MessageBase(BaseModel):
    role: Literal["user", "assistant", "system"] = "user"
    content: str
    speaker: Optional[str] = None


class MessageOut(BaseModel):
    id: str
    seq: int
    role: str
    speaker: str
    content: str
    image_id: Optional[str] = None
    created_at: str


class GenerateRequest(BaseModel):
    speaker: Optional[str] = None
    num_messages: Optional[int] = Field(default=None, ge=1, le=5)
    stream: bool = False
    reminder_override: Optional[str] = None
    extra_instruction: str = ""
    include_lore: Optional[bool] = None
    include_memory: Optional[bool] = None


class GenerateResponse(BaseModel):
    chat_id: str
    messages: list[MessageOut]
    raw_text: str
    prompt_chars: int


class ImageRequest(BaseModel):
    prompt: str = Field(min_length=1)
    negative_prompt: str = ""
    shape: Literal["square", "portrait", "landscape"] = "square"
    seed: int = -1
    guidance_scale: float = Field(default=7.0, ge=1.0, le=30.0)
    style: str = ""


class ImageOut(BaseModel):
    id: str
    chat_id: Optional[str] = None
    prompt: str
    negative_prompt: str
    shape: str
    resolution: str
    seed: int
    file_extension: str
    width: int
    height: int
    provider: str
    download_url: str
    data_url: Optional[str] = None
    created_at: str


class ChatImageRequest(ImageRequest):
    speaker: Optional[str] = None
    as_message: bool = True


class MemorySummarizeRequest(BaseModel):
    max_messages: int = Field(default=50, ge=2, le=200)
    append: bool = False
