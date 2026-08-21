from pathlib import Path

from fastapi.testclient import TestClient

from app.club_server import app
from tools.club_xlsx_calculator import CalculationResult, calculate, load_xlsx, write_result_xlsx


def test_write_result_xlsx_can_be_read_back(tmp_path: Path) -> None:
    result = CalculationResult(
        sheet_name="明细",
        row_count=2,
        club_received=300.0,
        total_player_payout=180.0,
        club_profit=120.0,
        player_payouts={"张三": 100.0, "李四": 80.0},
        detected_columns={"俱乐部收款列": "订单金额", "打手金额列": "打手佣金"},
    )
    path = tmp_path / "result.xlsx"
    path.write_bytes(write_result_xlsx(result, source_filename="source.xlsx"))

    sheets = load_xlsx(path)
    assert set(sheets) == {"汇总", "打手明细"}
    assert ["俱乐部收益", "120"] in sheets["汇总"]
    assert ["张三", "100"] in sheets["打手明细"]


def test_include_status_requires_status_column() -> None:
    sheets = {"明细": [["俱乐部收款", "打手佣金", "打手"], ["100", "70", "张三"]]}
    try:
        calculate(sheets, "明细", None, None, None, None, None, {"已完成"})
    except ValueError as exc:
        assert "状态列" in str(exc)
    else:
        raise AssertionError("include_status without status column should fail")


def test_club_server_serves_page_and_rejects_non_xlsx() -> None:
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        response = client.post("/club-calculator/calculate", files={"file": ("bad.txt", b"bad", "text/plain")})
        assert response.status_code == 400
        assert "xlsx" in response.json()["detail"]
