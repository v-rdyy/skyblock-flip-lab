"""FastAPI shell for the Stage 8 read-only artifact dashboard."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles


ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_ARTIFACT_DIR = ROOT / "artifacts" / "leaderboard"


class ArtifactStore:
    def __init__(self, artifact_dir: str | Path) -> None:
        self.artifact_dir = Path(artifact_dir)

    def leaderboard(self) -> dict[str, Any]:
        path = self.artifact_dir / "leaderboard.json"
        if not path.exists():
            raise FileNotFoundError(path)
        with path.open() as handle:
            return json.load(handle)

    def item(self, product_id: str) -> dict[str, Any]:
        allowed = {
            str(item["product_id"])
            for item in self.leaderboard().get("items", [])
        }
        if product_id not in allowed:
            raise KeyError(product_id)
        path = self.artifact_dir / "items" / f"{product_id}.json"
        if not path.exists():
            raise FileNotFoundError(path)
        with path.open() as handle:
            return json.load(handle)


def create_app(artifact_dir: str | Path = DEFAULT_ARTIFACT_DIR) -> FastAPI:
    app = FastAPI(
        title="Bazaar ML Console",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    store = ArtifactStore(artifact_dir)

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/leaderboard")
    def leaderboard() -> JSONResponse:
        try:
            payload = store.leaderboard()
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail="Leaderboard artifacts are not available") from exc
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.get("/api/items/{product_id}")
    def item(product_id: str) -> JSONResponse:
        try:
            payload = store.item(product_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown product") from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail="Item artifact is not available") from exc
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app(os.environ.get("LEADERBOARD_ARTIFACT_DIR", DEFAULT_ARTIFACT_DIR))

