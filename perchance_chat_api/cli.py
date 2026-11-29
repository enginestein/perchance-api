from __future__ import annotations

import uvicorn

from .config import settings


def main() -> None:
    uvicorn.run("perchance_chat_api.main:app", host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
