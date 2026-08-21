from __future__ import annotations

import base64
import tempfile
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from tools.club_xlsx_calculator import calculate, load_xlsx, write_result_xlsx

router = APIRouter(prefix="/club-calculator", tags=["club-calculator"])


class ClubCalculationResponse(BaseModel):
    filename: str
    sheet_name: str
    row_count: int
    club_received: float
    total_player_payout: float
    club_profit: float
    player_payouts: dict[str, float]
    detected_columns: dict[str, str | None]
    export_filename: str
    export_xlsx_base64: str


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


@router.post("/calculate", response_model=ClubCalculationResponse)
async def calculate_club_xlsx(
    file: UploadFile = File(...),
    sheet: str | None = Form(None),
    club_col: str | None = Form(None),
    player_col: str | None = Form(None),
    player_name_col: str | None = Form(None),
    profit_col: str | None = Form(None),
    status_col: str | None = Form(None),
    include_status: str | None = Form(None),
) -> ClubCalculationResponse:
    filename = Path(file.filename or "uploaded.xlsx").name
    if Path(filename).suffix.lower() != ".xlsx":
        raise HTTPException(400, "请上传 .xlsx 文件")

    raw = await file.read(20_000_001)
    if len(raw) > 20_000_000:
        raise HTTPException(400, "文件超过 20MB，请拆分后再上传")
    if not raw:
        raise HTTPException(400, "上传文件为空")

    statuses = None
    if include_status and include_status.strip():
        statuses = {item.strip() for item in include_status.replace("，", ",").split(",") if item.strip()}

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as temp_file:
            temp_file.write(raw)
            temp_path = Path(temp_file.name)

        sheets = load_xlsx(temp_path)
        result = calculate(
            sheets=sheets,
            sheet_name=_blank_to_none(sheet),
            club_col=_blank_to_none(club_col),
            player_col=_blank_to_none(player_col),
            player_name_col=_blank_to_none(player_name_col),
            profit_col=_blank_to_none(profit_col),
            status_col=_blank_to_none(status_col),
            include_status=statuses,
        )
        export_bytes = write_result_xlsx(result, source_filename=filename)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"计算失败：{exc}") from exc
    finally:
        if temp_path:
            temp_path.unlink(missing_ok=True)

    stem = Path(filename).stem or "club_calculation"
    export_filename = f"{stem}_结算结果_{uuid4().hex[:8]}.xlsx"
    return ClubCalculationResponse(
        filename=filename,
        sheet_name=result.sheet_name,
        row_count=result.row_count,
        club_received=result.club_received,
        total_player_payout=result.total_player_payout,
        club_profit=result.club_profit,
        player_payouts=result.player_payouts,
        detected_columns=result.detected_columns,
        export_filename=export_filename,
        export_xlsx_base64=base64.b64encode(export_bytes).decode("ascii"),
    )
