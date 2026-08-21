from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.club_calculator import router as club_calculator_router

app = FastAPI(title="Club XLSX Calculator", version="0.1.0")
app.include_router(club_calculator_router)
app.mount("/static", StaticFiles(directory="web"), name="static")


@app.get("/", include_in_schema=False)
def club_calculator_page() -> FileResponse:
    return FileResponse("web/club-calculator.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
