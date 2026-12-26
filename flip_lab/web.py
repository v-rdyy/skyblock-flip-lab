"""Read-only local UI for execution replay and forecast verification."""

import json
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import ledger
from .market import archive_paths, read_json
from .replay import ROOT, archive_request, execute, golden_request

STATIC = Path(__file__).parent / "static"
LIVE = Path(os.environ.get("FLIP_ARCHIVE", ROOT / "artifacts" / "flip-lab" / "live"))
LEDGER = ROOT / "artifacts" / "flip-lab" / "ledger.sqlite"

app = FastAPI(title="Bazaar Flip Lab", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def page():
    return FileResponse(STATIC / "index.html")


@app.get("/api/archive")
def archive_status():
    paths = archive_paths(LIVE)
    if not paths:
        return {"snapshots": 0, "products": [], "latest_source_at_ms": None}
    latest = read_json(paths[-1])
    payload = latest["payload"]
    return {
        "snapshots": len(paths),
        "products": sorted(payload["products"]),
        "latest_source_at_ms": payload["lastUpdated"],
    }


@app.get("/api/replay")
def replay(
    source: str = Query("fixture", pattern="^(fixture|archive)$"),
    product: str | None = Query(None, max_length=100),
    quantity: int | None = Query(None, ge=1, le=100_000_000),
    delay_ms: int | None = Query(None, ge=0, le=86_400_000),
    horizon_ms: int | None = Query(None, ge=1000, le=86_400_000),
    fee_bps: int | None = Query(None, ge=0, le=10_000),
    flow_bps: int | None = Query(None, ge=0, le=10_000),
):
    changes = {key: value for key, value in {
        "quantity": quantity, "entry_delay_ms": delay_ms, "horizon_ms": horizon_ms,
        "sell_tax_bps": fee_bps, "assumed_trade_share_bps": flow_bps,
    }.items() if value is not None}
    try:
        if source == "fixture":
            request, coverage = golden_request(), {"fixtures": 1}
            request["policy"].update(changes)
            provenance = "synthetic_fixture"
        else:
            if not product:
                raise ValueError("Choose an archived product")
            paths = archive_paths(LIVE)[-120:]
            request, coverage = archive_request(paths, product, **changes)
            provenance = "observed_quotes"
        return {
            "provenance": provenance,
            "coverage": coverage,
            "timeline": [
                {**book, "bids": book["bids"][:1], "asks": book["asks"][:1]}
                for book in request["books"]
            ],
            **execute(request),
        }
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/ledger")
def ledger_status():
    try:
        verification = ledger.verify(LEDGER)
        records = ledger.read_events(LEDGER)
        recent = [{**json.loads(row["payload"]), "sequence": row["sequence"]} for row in records[-20:]]
        return {**verification, "recent": list(reversed(recent))}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
