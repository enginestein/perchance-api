from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from typing import Optional

import httpx
from playwright.async_api import Page

from .browser import BrowserSession, open_browser_session
from .config import Settings
from .perchance import PerchanceError

RESOLUTIONS = {
    "square": "768x768",
    "portrait": "512x768",
    "landscape": "768x512",
}


@dataclass
class GeneratedImage:
    data_url: str
    file_extension: str
    width: int
    height: int
    provider: str


class ImageProvider:
    async def generate(
        self,
        prompt: str,
        negative_prompt: str = "",
        shape: str = "square",
        seed: int = -1,
        guidance_scale: float = 7.0,
        style: str = "",
    ) -> GeneratedImage:
        raise NotImplementedError

    async def close(self) -> None:
        return None


class HTTPImageProvider(ImageProvider):
    """Works with any JSON image endpoint (local SD WebUI, OpenRouter, etc.)."""

    def __init__(self, settings: Settings) -> None:
        if not settings.image_api_url:
            raise PerchanceError("ACC_IMAGE_API_URL must be set for the http image provider")
        self.url = settings.image_api_url
        self.key = settings.image_api_key
        self.timeout = settings.image_timeout_seconds

    async def generate(
        self, prompt: str, negative_prompt: str = "", shape: str = "square",
        seed: int = -1, guidance_scale: float = 7.0, style: str = "",
    ) -> GeneratedImage:
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        payload = {
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "shape": shape,
            "resolution": RESOLUTIONS.get(shape, "768x768"),
            "seed": seed,
            "guidance_scale": guidance_scale,
            "style": style,
        }
        async with httpx.AsyncClient(timeout=self.timeout, headers=headers) as client:
            response = await client.post(self.url, json=payload)
            response.raise_for_status()
            data = response.json()
        data_url = data.get("data_url") or data.get("image")
        url = data.get("url")
        if not data_url and url:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                image_response = await client.get(url)
                image_response.raise_for_status()
                mime = image_response.headers.get("content-type", "image/png").split(";")[0]
                encoded = base64.b64encode(image_response.content).decode("ascii")
                data_url = f"data:{mime};base64,{encoded}"
        if not data_url:
            raise PerchanceError("image endpoint returned no image data")
        if not data_url.startswith("data:"):
            data_url = f"data:image/png;base64,{data_url}"
        ext = data.get("file_extension", "png").lstrip(".")
        if "jpeg" in data_url[:40] or "jpg" in data_url[:40]:
            ext = "jpg"
        return GeneratedImage(data_url, ext, int(data.get("width") or 0), int(data.get("height") or 0), "http")


class PerchanceImageProvider(ImageProvider):
    """Best-effort browser automation of perchance.org/ai-text-to-image-generator.

    Perchance gates image generation behind an ad-access code and a one-time
    setup step. When that setup cannot complete, a clear PerchanceError is raised
    and you can switch to ACC_IMAGE_PROVIDER=http with your own endpoint.
    """

    PAGE_URL = "https://perchance.org/ai-text-to-image-generator"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._session: Optional[BrowserSession] = None
        self._page: Optional[Page] = None
        self._lock = asyncio.Lock()

    async def _start(self) -> None:
        if self._page is not None:
            return
        self._session = await open_browser_session(self.settings)
        self._page = await self._session.context.new_page()
        await self._page.goto(self.PAGE_URL, wait_until="domcontentloaded", timeout=60_000)
        await self._page.wait_for_timeout(4_000)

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

    async def generate(
        self, prompt: str, negative_prompt: str = "", shape: str = "square",
        seed: int = -1, guidance_scale: float = 7.0, style: str = "",
    ) -> GeneratedImage:
        async with self._lock:
            await self._start()
            page = self._page
            assert page is not None
            gen_frame = None
            for frame in page.frames:
                try:
                    if await frame.locator("#generateButtonEl").count():
                        gen_frame = frame
                        break
                except Exception:
                    pass
            if gen_frame is None:
                raise PerchanceError("could not find Perchance image generator controls")

            textareas = gen_frame.locator("textarea")
            if await textareas.count() == 0:
                raise PerchanceError("could not find Perchance prompt box")
            full_prompt = prompt
            if negative_prompt:
                full_prompt += f" (negative::: {negative_prompt})"
            if seed >= 0:
                full_prompt += f" (seed:::{seed})"
            if style:
                full_prompt += f" (style:::{style})"
            await textareas.last.fill(full_prompt)
            await gen_frame.locator("#generateButtonEl").click()

            image_frame = None
            for _ in range(30):
                await page.wait_for_timeout(1000)
                matches = [f for f in page.frames if "image-generation.perchance.org/embed" in f.url]
                if matches:
                    image_frame = matches[0]
                    break
            if image_frame is None:
                raise PerchanceError("Perchance did not start image generation")

            deadline = asyncio.get_event_loop().time() + self.settings.image_timeout_seconds
            status = ""
            while asyncio.get_event_loop().time() < deadline:
                info = await image_frame.evaluate(
                    """() => {
                      const img = [...document.querySelectorAll('img')].find(e => e.src && e.src.length > 100);
                      return {
                        src: img ? img.src : '',
                        width: img ? img.naturalWidth : 0,
                        height: img ? img.naturalHeight : 0,
                        status: (document.body.innerText || '').slice(0, 200)
                      };
                    }"""
                )
                status = info.get("status", "")
                if info.get("width", 0) > 0 and info.get("src"):
                    src = info["src"]
                    if src.startswith("blob:"):
                        src = await image_frame.evaluate(
                            "async (u) => { const b = await (await fetch(u)).blob(); "
                            "return await new Promise(r => { const f = new FileReader(); "
                            "f.onload = () => r(f.result); f.readAsDataURL(b); }); }",
                            src,
                        )
                    if not src.startswith("data:"):
                        data = await image_frame.evaluate(
                            "async (u) => { const r = await fetch(u); const b = await r.blob(); "
                            "return await new Promise(res => { const f = new FileReader(); "
                            "f.onload = () => res(f.result); f.readAsDataURL(b); }); }",
                            src,
                        )
                        src = data
                    ext = "jpg" if "jpeg" in src[:40] or "jpg" in src[:40] else "png"
                    return GeneratedImage(
                        src, ext, int(info["width"]), int(info["height"]), "perchance"
                    )
                await page.wait_for_timeout(1500)
            raise PerchanceError(
                "Perchance image generation did not finish (last status: "
                f"{status!r}). Their ad-access/one-time setup may be required; "
                "use ACC_IMAGE_PROVIDER=http with your own endpoint instead."
            )


def make_image_provider(settings: Settings) -> ImageProvider:
    if settings.image_provider == "http":
        return HTTPImageProvider(settings)
    return PerchanceImageProvider(settings)
