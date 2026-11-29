from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Any, Awaitable, Callable, Optional

from playwright.async_api import Page

from .browser import BrowserSession, open_browser_session
from .config import Settings
from .utils import approx_tokens, new_id

TEXT_ORIGIN = "https://text-generation.perchance.org"
EMBED_URL = f"{TEXT_ORIGIN}/embed?thread=0"

# Runs inside the browser page: streams /api/generate SSE lines to Python.
_STREAM_JS = """
async ({url, body}) => {
  const response = await fetch(url, {method: 'POST', body: JSON.stringify(body)});
  if (response.status !== 200) {
    return {status: response.status, text: (await response.text()).slice(0, 4000)};
  }
  const newKey = response.headers.get('x-new-user-key') || '';
  const shouldReverify = response.headers.get('x-should-reverify') === '1';
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let final = null;
  while (true) {
    const {value, done} = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, {stream: true});
    let idx;
    while ((idx = buffer.indexOf('\\n')) !== -1) {
      const line = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 1);
      if (line.startsWith('t:')) {
        try {
          let chunk = JSON.parse(line.slice(2));
          if (chunk && typeof chunk === 'object') chunk = chunk.text || '';
          if (typeof chunk === 'string' && chunk) await window.__accEmit(chunk);
        } catch (e) { /* ignore malformed chunk */ }
      } else if (line.startsWith('data:')) {
        try { final = JSON.parse(line.slice(5)); } catch (e) { /* ignore */ }
      }
    }
  }
  return {status: 200, final, newKey, shouldReverify};
}
"""


class PerchanceError(RuntimeError):
    """Perchance service or protocol error."""

    def __init__(self, message: str, status: str = "") -> None:
        super().__init__(message)
        self.status = status


class PerchanceTextBackend:
    """Drives Perchance's text-generation embed through a real Chrome context.

    Direct HTTP calls are rejected by Cloudflare, so verification and generation
    are performed with ``fetch`` inside the browser page. Only the resulting text
    is returned to the API server.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._session: Optional[BrowserSession] = None
        self._page: Optional[Page] = None
        self._lock = asyncio.Lock()
        self._verified_at = 0.0
        self._last_request_at = 0.0
        self._sink: Optional[Callable[[str], Awaitable[None]]] = None
        self._emit_ready = False
        self._buffer: list[str] = []

    async def start(self) -> None:
        if self._page is not None:
            return
        self._session = await open_browser_session(self.settings)
        self._page = await self._session.context.new_page()
        try:
            response = await self._page.goto(
                EMBED_URL, wait_until="domcontentloaded", timeout=60_000
            )
        except Exception as exc:  # pragma: no cover - network dependent
            await self.close()
            raise PerchanceError(f"could not open Perchance embed: {exc}") from exc
        if response is None or response.status != 200:
            await self.close()
            raise PerchanceError(
                "Perchance embed was blocked by Cloudflare. Try ACC_HEADLESS=false "
                "with a visible Chrome window, or retry in a few minutes."
            )
        # The embed installs its message listener during startup; posting too early
        # is silently ignored.
        await self._page.wait_for_timeout(1500)
        await self._page.bring_to_front()

    async def close(self) -> None:
        if self._page is not None:
            try:
                await self._page.close()
            except Exception:
                pass
        if self._session is not None:
            await self._session.close()
            self._session = None
        self._page = None
        self._emit_ready = False
        self._verified_at = 0.0

    async def health(self) -> dict[str, Any]:
        verified = False
        if self._page is not None:
            try:
                verified = bool(await self._read_key())
            except Exception:
                verified = False
        return {
            "backend": "perchance-browser",
            "mode": "attached" if self.settings.chrome_cdp_url else "launched",
            "browser_started": self._page is not None and not self._page.is_closed(),
            "verified": verified,
        }

    async def _receive_chunk(self, text: str) -> None:
        self._buffer.append(text)
        if self._sink is not None:
            await self._sink(text)

    async def _humanize(self, seconds: float) -> None:
        page = self._require_page()
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            await page.mouse.move(
                random.randint(50, 1100), random.randint(50, 700),
                steps=random.randint(5, 15),
            )
            await page.wait_for_timeout(random.randint(80, 250))

    def _require_page(self) -> Page:
        if self._page is None:
            raise PerchanceError("backend is not started")
        return self._page

    async def _read_key(self) -> str:
        page = self._require_page()
        keys = await page.evaluate(
            "() => Object.keys(localStorage).filter(k => k.includes('userKey'))"
        )
        for key in keys:
            value = await page.evaluate("(k) => localStorage.getItem(k)", key)
            if value and len(value) >= 16:
                return value
        return ""

    async def _read_browser_id(self) -> str:
        return await self._require_page().evaluate(
            "() => localStorage.getItem('generation-v2-browser') || ''"
        )

    async def _verify(self, force: bool = False) -> tuple[str, str]:
        page = self._require_page()
        if not force and self._verified_at and time.time() - self._verified_at < 90:
            key = await self._read_key()
            if key:
                return await self._read_browser_id(), key

        await page.evaluate("() => window.postMessage({type:'verifyUser'}, '*')")
        deadline = time.monotonic() + self.settings.verify_timeout_seconds
        while time.monotonic() < deadline:
            await self._humanize(3)
            key = await self._read_key()
            if key:
                self._verified_at = time.time()
                return await self._read_browser_id(), key
            await page.wait_for_timeout(400)
        raise PerchanceError(
            "Turnstile verification timed out. A visible Chrome window and normal "
            "mouse interaction are usually required; check ACC_VERIFY_TIMEOUT_SECONDS."
        )

    async def _rate_limit(self) -> None:
        wait = 0.6 - (time.monotonic() - self._last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)

    async def _ensure_emit(self) -> None:
        # Exposing a binding injects a script into the page. Doing this before the
        # initial Cloudflare/Turnstile check makes verification fail, so install it
        # only after the identity has been obtained.
        if not self._emit_ready:
            await self._require_page().expose_function("__accEmit", self._receive_chunk)
            self._emit_ready = True

    async def generate(
        self,
        instruction: str,
        start_with: str,
        stop_sequences: list[str],
        *,
        generator_name: str = "ai-character-chat",
        on_chunk: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> str:
        """Generate text and return the concatenated streamed result."""
        async with self._lock:
            await self.start()
            page = self._require_page()
            last_error: Optional[Exception] = None
            for attempt in range(3):
                await self._rate_limit()
                browser_id, user_key = await self._verify(force=attempt > 0)
                if not browser_id or not user_key:
                    raise PerchanceError("missing Perchance identity")
                await self._ensure_emit()
                request_id = new_id("aiTextCompletion")
                url = (
                    f"{TEXT_ORIGIN}/api/generate?browserId={browser_id}"
                    f"&userKey={user_key}&thread=0&requestId={request_id}"
                    f"&__cacheBust={random.random()}"
                )
                body = {
                    "instruction": instruction,
                    "startWith": start_with,
                    "stopSequences": stop_sequences,
                    "generatorName": generator_name,
                    "instructionTokenCount": approx_tokens(instruction),
                    "startWithTokenCount": approx_tokens(start_with),
                    "didMiddleOut": False,
                }
                self._buffer = []
                self._sink = on_chunk
                self._last_request_at = time.monotonic()
                try:
                    result = await asyncio.wait_for(
                        page.evaluate(_STREAM_JS, {"url": url, "body": body}),
                        timeout=self.settings.generate_timeout_seconds,
                    )
                except asyncio.TimeoutError as exc:
                    last_error = PerchanceError("generation timed out")
                    raise last_error from exc
                except Exception as exc:
                    last_error = PerchanceError(f"generation failed: {exc}")
                    raise last_error from exc
                finally:
                    self._sink = None

                if isinstance(result, dict) and result.get("newKey"):
                    await page.evaluate(
                        "([k]) => { for (const key of Object.keys(localStorage)) "
                        "if (key.includes('userKey')) localStorage.setItem(key, k); }",
                        [result["newKey"]],
                    )
                    self._verified_at = 0.0
                status = result.get("status") if isinstance(result, dict) else None
                if status == 200:
                    return "".join(self._buffer)
                raw = str(result.get("text", "")) if isinstance(result, dict) else str(result)
                parsed: dict[str, Any] = {}
                if raw.lstrip().startswith("{"):
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        pass
                code = str(parsed.get("status") or status or "unknown")
                if code == "invalid_key" and attempt < 2:
                    self._verified_at = 0.0
                    await page.evaluate(
                        "() => { for (const k of Object.keys(localStorage)) "
                        "if (k.includes('userKey')) localStorage.removeItem(k); }"
                    )
                    continue
                if code in ("network_busy", "server_restarting", "fetch_failure") and attempt < 2:
                    await asyncio.sleep(2 + attempt * 2)
                    continue
                raise PerchanceError(f"Perchance generation error: {code}", status=code)
            raise last_error or PerchanceError("generation failed")
