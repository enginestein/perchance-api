from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from .config import Settings


@dataclass
class BrowserSession:
    """A Playwright session that either owns Chrome or attaches to your Chrome."""

    playwright: Playwright
    browser: Browser
    context: BrowserContext
    owns_browser: bool
    owns_context: bool

    async def close(self) -> None:
        # Pages are closed by the caller. We only tear down resources we created.
        if self.owns_context:
            await self.context.close()
        if self.owns_browser:
            await self.browser.close()
        await self.playwright.stop()


async def open_browser_session(settings: Settings) -> BrowserSession:
    """Open a Chrome context using either CDP attachment or a fresh launch.

    When ``ACC_CHROME_CDP_URL`` is set, Playwright connects to an already-running
    Chrome and uses its first context. A new tab is created there, so it shares
    that browser's localStorage (including Perchance's ``userKey``) and cookies.
    """
    playwright = await async_playwright().start()
    try:
        if settings.chrome_cdp_url:
            browser = await playwright.chromium.connect_over_cdp(settings.chrome_cdp_url)
            owns_browser = False
            contexts = browser.contexts
            if contexts:
                context = contexts[0]
                owns_context = False
            else:
                context = await browser.new_context(
                    viewport={"width": 1280, "height": 800},
                )
                owns_context = True
        else:
            args = ["--disable-blink-features=AutomationControlled"]
            if settings.browser_offscreen:
                args += ["--window-position=-32000,-32000", "--window-size=800,600"]
            launch: dict[str, Any] = {
                "headless": settings.headless,
                "args": args,
            }
            if settings.chrome_channel:
                launch["channel"] = settings.chrome_channel
            browser = await playwright.chromium.launch(**launch)
            owns_browser = True
            context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
            )
            owns_context = True
        return BrowserSession(
            playwright=playwright,
            browser=browser,
            context=context,
            owns_browser=owns_browser,
            owns_context=owns_context,
        )
    except Exception:
        await playwright.stop()
        raise
