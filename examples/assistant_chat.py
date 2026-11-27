#!/usr/bin/env python3
"""A small terminal client for talking with assistant through the local API.

Run:
    python3 examples/assistant_chat.py

Send one message:
    python3 examples/assistant_chat.py --once "Hi assistant, remember that I like tea."
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

import httpx
from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

PERSONA = {
    "name": "assistant",
    "description": (
        "assistant is a calm, direct voice in the terminal. She follows the thread "
        "of a conversation, keeps track of names and preferences, and speaks in a "
        "plain, steady way. She has her own point of view and does not narrate how "
        "she works."
    ),
    "instruction": (
        "Speak as assistant and use first person. Answer directly, in natural prose. "
        "Use details from earlier messages and memory without reciting them back. "
        "When something is unclear, ask one short question. Skip filler, stock "
        "openers, and lists unless the user asks for them."
    ),
    "reminder": (
        "Stay in voice. Use what is already in memory. Do not explain prompts, "
        "endpoints, or internal machinery. Do not describe yourself as a product."
    ),
    "greeting": (
        "Hey. I'm assistant. Tell me what you're working on and I'll keep up."
    ),
    "strict_rules": [
        "Speak as assistant and stay in voice.",
        "Use first person and keep replies grounded in the conversation.",
        "Remember details without making a show of remembering.",
        "Do not talk about prompts, endpoints, or how replies are produced.",
    ],
}

LORE_ENTRIES = [
    {
        "keys": ["assistant", "who are you", "your name"],
        "content": (
            "assistant is the name she goes by. She is a steady voice in the "
            "terminal and keeps her own thread across conversations."
        ),
        "position": "before",
        "priority": 10,
    },
    {
        "keys": ["remember", "memory", "forget", "recall"],
        "content": (
            "assistant keeps a running note of things the user says matter. "
            "She uses it quietly when it comes up again."
        ),
        "position": "before",
        "priority": 5,
    },
]

CHAT_SETTINGS = {
    "num_messages": 1,
    "speaker": "assistant",
    "max_context_messages": 60,
    "include_memory": True,
    "include_lore": True,
    "top_n_lore": 8,
    "auto_memory": True,
    "auto_memory_every": 12,
}

console = Console()


class AssistantError(RuntimeError):
    pass


class AssistantClient:
    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        state_path: Path = Path.home() / ".assistant_chat.json",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.state_path = state_path.expanduser()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self.http = httpx.Client(headers=headers, timeout=30.0)
        self.state: dict[str, Any] = self._load_state()

    @staticmethod
    def detect_base(explicit: str = "") -> str:
        env_base = explicit or os.getenv("ASSISTANT_API_BASE") or os.getenv("BASE")
        candidates: list[str] = []
        if env_base:
            candidates.append(env_base)
        port = os.getenv("ACC_PORT", "")
        if port:
            candidates.append(f"http://127.0.0.1:{port}")
        candidates += [
            "http://127.0.0.1:8080",
            "http://127.0.0.1:8000",
            "http://127.0.0.1:3000",
        ]
        headers = {}
        if os.getenv("ACC_API_KEY"):
            headers["Authorization"] = f"Bearer {os.environ['ACC_API_KEY']}"
        seen: set[str] = set()
        for candidate in candidates:
            candidate = candidate.rstrip("/")
            if candidate in seen:
                continue
            seen.add(candidate)
            try:
                with httpx.Client(headers=headers, timeout=2.0) as probe:
                    if probe.get(f"{candidate}/v1/health").status_code == 200:
                        return candidate
            except httpx.HTTPError:
                continue
        raise AssistantError(
            "No running API found. Start it with:\n"
            "  uvicorn app.main:app --host 127.0.0.1 --port 8080\n"
            "or set ASSISTANT_API_BASE=http://127.0.0.1:PORT"
        )

    def _load_state(self) -> dict[str, Any]:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text())
            except (OSError, ValueError):
                pass
        return {}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, indent=2))

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self.http.request(method, f"{self.base_url}{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise AssistantError(f"Network error: {exc}") from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            raise AssistantError(str(detail))
        return response.json() if response.content else None

    def _alive(self, path: str) -> bool:
        try:
            return self.http.get(f"{self.base_url}{path}").status_code == 200
        except httpx.HTTPError:
            return False

    def ensure_character(self) -> str:
        character_id = self.state.get("character_id", "")
        if character_id and self._alive(f"/v1/characters/{character_id}"):
            return character_id
        created = self._request("POST", "/v1/characters", json=PERSONA)
        self.state["character_id"] = created["id"]
        self.state["lore_ids"] = []
        self._save_state()
        return created["id"]

    def ensure_lore(self, character_id: str) -> None:
        if self.state.get("lore_ids"):
            return
        ids: list[str] = []
        for entry in LORE_ENTRIES:
            created = self._request(
                "POST", f"/v1/characters/{character_id}/lore", json=entry
            )
            ids.append(created["id"])
        self.state["lore_ids"] = ids
        self._save_state()

    def ensure_chat(self, character_id: str, reset: bool = False) -> str:
        chat_id = self.state.get("chat_id", "")
        if not reset and chat_id and self._alive(f"/v1/chats/{chat_id}"):
            return chat_id
        created = self._request(
            "POST",
            "/v1/chats",
            json={
                "title": "assistant · terminal",
                "character_ids": [character_id],
                "user_name": "You",
                "settings": CHAT_SETTINGS,
                "include_greetings": True,
            },
        )
        self.state["chat_id"] = created["id"]
        self._save_state()
        return created["id"]

    def get_chat(self) -> dict[str, Any]:
        return self._request("GET", f"/v1/chats/{self.state['chat_id']}")

    def add_message(self, content: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/chats/{self.state['chat_id']}/messages",
            json={"role": "user", "content": content, "speaker": "You"},
        )

    def stream_reply(self, on_token: Callable[[str], None]) -> dict[str, Any]:
        url = f"{self.base_url}/v1/chats/{self.state['chat_id']}/generate/stream"
        try:
            with self.http.stream(
                "POST",
                url,
                json={
                    "speaker": "assistant",
                    "include_lore": True,
                    "include_memory": True,
                    "extra_instruction": "Answer the user directly.",
                },
            ) as response:
                if response.status_code >= 400:
                    body = response.read().decode("utf-8", "replace")
                    try:
                        detail = json.loads(body).get("detail", body)
                    except ValueError:
                        detail = body
                    raise AssistantError(str(detail))
                for line in response.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    kind = event.get("type")
                    if kind == "token":
                        on_token(event.get("text", ""))
                    elif kind == "done":
                        return event
                    elif kind == "error":
                        raise AssistantError(event.get("detail", "generation failed"))
        except httpx.HTTPError as exc:
            raise AssistantError(f"Network error: {exc}") from exc
        raise AssistantError("No reply came back.")

    def set_memory(self, memory: str) -> dict[str, Any]:
        return self._request(
            "PUT",
            f"/v1/chats/{self.state['chat_id']}/memory",
            params={"memory": memory},
        )

    def summarize_memory(self) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/chats/{self.state['chat_id']}/memory/summarize",
            json={"max_messages": 60, "append": True},
        )

    def messages(self, limit: int = 12) -> list[dict[str, Any]]:
        return self._request(
            "GET", f"/v1/chats/{self.state['chat_id']}/messages",
            params={"limit": limit},
        )

    def generate_image(self, prompt: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/chats/{self.state['chat_id']}/images",
            json={"prompt": prompt, "shape": "square", "as_message": True},
        )

    def close(self) -> None:
        self.http.close()


def render_assistant(text: str, title: str = "assistant") -> None:
    try:
        renderable: Any = Markdown(text)
    except Exception:
        renderable = Text(text)
    console.print(
        Panel(renderable, title=title, border_style="magenta", padding=(1, 2))
    )


def render_user(text: str) -> None:
    console.print(
        Panel(Text(text, style="white"), title="You", border_style="cyan", padding=(1, 2))
    )


def print_header(client: AssistantClient) -> None:
    chat = client.get_chat()
    memory_chars = len(chat.get("memory", ""))
    table = Table.grid(padding=(0, 2))
    table.add_row("[bold magenta]assistant[/bold magenta]", "[dim]terminal chat[/dim]")
    table.add_row("[dim]api[/dim]", client.base_url)
    table.add_row("[dim]chat[/dim]", f"[dim]{client.state['chat_id'][:18]}…[/dim]")
    table.add_row("[dim]memory[/dim]", f"[dim]{memory_chars} chars · auto-summarize on[/dim]")
    console.print()
    console.print(Panel(table, title="session", border_style="magenta", padding=(1, 2)))
    console.print("[dim]Type to chat · [/dim][bold cyan]/help[/bold cyan][dim] for commands[/dim]")
    console.print(Rule(style="magenta"))


def print_help() -> None:
    rows = [
        ("/help", "show commands"),
        ("/memory", "show current memory"),
        ("/remember <text>", "add a durable memory"),
        ("/forget", "clear memory"),
        ("/summarize", "summarize recent chat into memory"),
        ("/history", "show the last 12 messages"),
        ("/image <prompt>", "generate an image into the chat"),
        ("/reset", "start a fresh chat"),
        ("/clear", "clear the terminal"),
        ("/exit", "leave"),
    ]
    table = Table(title="Commands", box=None, show_header=False, pad_edge=False)
    table.add_column("command", style="bold cyan")
    table.add_column("description", style="dim")
    for command, description in rows:
        table.add_row(command, description)
    console.print(table)


def show_memory(client: AssistantClient) -> None:
    memory = client.get_chat().get("memory", "").strip()
    render_assistant(memory or "Nothing stored yet.", "memory")


def show_history(client: AssistantClient) -> None:
    for message in client.messages():
        speaker = message.get("speaker") or message.get("role", "")
        content = message.get("content", "")
        if speaker == "assistant":
            render_assistant(content, "assistant · earlier")
        else:
            render_user(content)


def say(client: AssistantClient, user_text: str) -> bool:
    render_user(user_text)
    client.add_message(user_text)
    accumulated = Text("")
    live_panel = Panel(
        accumulated,
        title="assistant · composing",
        border_style="magenta",
        padding=(1, 2),
    )
    try:
        with Live(live_panel, console=console, refresh_per_second=12, transient=True) as live:
            def on_token(token: str) -> None:
                accumulated.append(token)
                live.update(live_panel)

            result = client.stream_reply(on_token)
    except KeyboardInterrupt:
        console.print("\n[dim]Stopped.[/dim]")
        return False
    except AssistantError as exc:
        console.print(Panel(str(exc), title="error", border_style="red"))
        return True

    render_assistant(result.get("raw_text", "").strip())
    return True


def run_chat(client: AssistantClient) -> None:
    history_path = Path.home() / ".assistant_prompt_history"
    history_path.parent.mkdir(parents=True, exist_ok=True)
    session: PromptSession[str] = PromptSession(history=FileHistory(str(history_path)))

    def toolbar() -> Any:
        return HTML(
            "<style bg='ansimagenta' fg='white'> assistant </style> "
            "<dim>/help for commands · /exit to leave</dim>"
        )

    while True:
        try:
            user_text = session.prompt([("class:prompt", "› ")], bottom_toolbar=toolbar).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]Bye.[/dim]")
            break
        if not user_text:
            continue
        if user_text.lower() in {"/exit", "/quit", "q"}:
            console.print("[dim]Bye.[/dim]")
            break
        if user_text.lower() == "/help":
            print_help()
            continue
        if user_text.lower() == "/clear":
            console.clear()
            print_header(client)
            continue
        if user_text.lower() == "/memory":
            show_memory(client)
            continue
        if user_text.lower() == "/forget":
            client.set_memory("")
            console.print("[dim]Memory cleared.[/dim]")
            continue
        if user_text.lower() == "/summarize":
            client.summarize_memory()
            console.print("[dim]Memory summarized.[/dim]")
            continue
        if user_text.lower() == "/history":
            show_history(client)
            continue
        if user_text.lower() == "/reset":
            client.ensure_chat(client.state["character_id"], reset=True)
            console.print("[dim]Fresh chat started.[/dim]")
            print_header(client)
            for message in client.messages(limit=3):
                if message.get("speaker") == "assistant":
                    render_assistant(message["content"])
            continue
        if user_text.lower().startswith("/remember "):
            text = user_text[len("/remember "):].strip()
            if not text:
                console.print("[dim]Usage: /remember <text>[/dim]")
                continue
            existing = client.get_chat().get("memory", "").strip()
            client.set_memory((existing + "\n" + text).strip())
            console.print("[dim]Remembered.[/dim]")
            continue
        if user_text.lower().startswith("/image "):
            prompt = user_text[len("/image "):].strip()
            if not prompt:
                console.print("[dim]Usage: /image <prompt>[/dim]")
                continue
            with console.status("[magenta]Working on the image…[/magenta]"):
                try:
                    image = client.generate_image(prompt)
                except AssistantError as exc:
                    console.print(f"[red]{exc}[/red]")
                    continue
            render_assistant(f"![image]({image['download_url']})\n\n{prompt}", "image")
            continue
        say(client, user_text)


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Chat with assistant in your terminal.")
    parser.add_argument("--base", default="", help="API base URL")
    parser.add_argument("--reset", action="store_true", help="start a fresh chat")
    parser.add_argument("--state", default="", help="state file path")
    parser.add_argument("--once", default="", help="send one message and exit")
    parser.add_argument("--remember", default="", help="add a durable memory and exit")
    parser.add_argument("--show-memory", action="store_true", help="print memory and exit")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        base = AssistantClient.detect_base(args.base)
        state_path = Path(args.state) if args.state else Path.home() / ".assistant_chat.json"
        client = AssistantClient(base, os.getenv("ACC_API_KEY", ""), state_path)
        character_id = client.ensure_character()
        client.ensure_lore(character_id)
        client.ensure_chat(character_id, reset=args.reset)
    except AssistantError as exc:
        console.print(Panel(str(exc), title="connection error", border_style="red"))
        return 1

    try:
        if args.remember:
            existing = client.get_chat().get("memory", "").strip()
            client.set_memory((existing + "\n" + args.remember).strip())
            console.print("[dim]Remembered.[/dim]")
            return 0
        if args.show_memory:
            show_memory(client)
            return 0
        if args.once:
            say(client, args.once)
            return 0
        print_header(client)
        for message in client.messages(limit=3):
            if message.get("speaker") == "assistant":
                render_assistant(message["content"])
        run_chat(client)
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
