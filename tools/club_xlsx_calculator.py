#!/usr/bin/env python3
"""俱乐部 .xlsx 结算计算工具。"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

NS = {
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "rel": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "pkgrel": "http://schemas.openxmlformats.org/package/2006/relationships",
}

CLUB_AMOUNT_CANDIDATES = ["俱乐部收到的钱", "俱乐部收款", "俱乐部收入", "俱乐部应收", "收款金额", "实收金额", "支付金额", "订单金额", "总金额", "金额"]
PLAYER_AMOUNT_CANDIDATES = ["打手收到的钱", "打手应收", "打手收益", "打手佣金", "打手金额", "代练金额", "陪玩金额", "支付打手", "打手工资"]
PLAYER_NAME_CANDIDATES = ["打手", "打手姓名", "打手名称", "代练", "陪玩", "玩家", "姓名", "昵称"]
PROFIT_CANDIDATES = ["俱乐部收益", "俱乐部利润", "俱乐部盈利", "利润", "收益"]
STATUS_CANDIDATES = ["状态", "订单状态", "结算状态"]


@dataclass
class SheetInfo:
    name: str
    path: str


@dataclass
class CalculationResult:
    sheet_name: str
    row_count: int
    club_received: float
    total_player_payout: float
    club_profit: float
    player_payouts: dict[str, float]
    detected_columns: dict[str, str | None]


def normalize_header(value: object) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def column_letters_to_index(cell_ref: str) -> int:
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    index = 0
    for ch in letters:
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return index - 1


def read_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    values: list[str] = []
    for si in root.findall("main:si", NS):
        texts = [node.text or "" for node in si.findall(".//main:t", NS)]
        values.append("".join(texts))
    return values


def read_sheet_infos(zf: zipfile.ZipFile) -> list[SheetInfo]:
    workbook = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_targets = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels.findall("pkgrel:Relationship", NS)}
    sheets: list[SheetInfo] = []
    for sheet in workbook.findall("main:sheets/main:sheet", NS):
        name = sheet.attrib["name"]
        rel_id = sheet.attrib[f"{{{NS['rel']}}}id"]
        target = rel_targets[rel_id].lstrip("/")
        path = target if target.startswith("xl/") else f"xl/{target}"
        sheets.append(SheetInfo(name=name, path=path))
    return sheets


def cell_text(cell: ET.Element, shared_strings: list[str]) -> str:
    cell_type = cell.attrib.get("t")
    value_node = cell.find("main:v", NS)
    if cell_type == "inlineStr":
        return "".join(node.text or "" for node in cell.findall(".//main:t", NS)).strip()
    if value_node is None or value_node.text is None:
        return ""
    raw = value_node.text
    if cell_type == "s":
        try:
            return shared_strings[int(raw)].strip()
        except (ValueError, IndexError):
            return raw.strip()
    if cell_type == "b":
        return "TRUE" if raw == "1" else "FALSE"
    return raw.strip()


def read_sheet_rows(zf: zipfile.ZipFile, sheet_path: str, shared_strings: list[str]) -> list[list[str]]:
    root = ET.fromstring(zf.read(sheet_path))
    rows: list[list[str]] = []
    for row in root.findall("main:sheetData/main:row", NS):
        current: list[str] = []
        for cell in row.findall("main:c", NS):
            cell_ref = cell.attrib.get("r", "")
            index = column_letters_to_index(cell_ref) if cell_ref else len(current)
            while len(current) <= index:
                current.append("")
            current[index] = cell_text(cell, shared_strings)
        rows.append(current)
    return rows


def load_xlsx(path: Path) -> dict[str, list[list[str]]]:
    if path.suffix.lower() != ".xlsx":
        raise ValueError("只支持 .xlsx 文件")
    with zipfile.ZipFile(path) as zf:
        shared_strings = read_shared_strings(zf)
        return {sheet.name: read_sheet_rows(zf, sheet.path, shared_strings) for sheet in read_sheet_infos(zf)}


def find_header_row(rows: list[list[str]]) -> int:
    candidate_words = set(CLUB_AMOUNT_CANDIDATES + PLAYER_AMOUNT_CANDIDATES + PLAYER_NAME_CANDIDATES + PROFIT_CANDIDATES + STATUS_CANDIDATES)
    normalized_candidates = {normalize_header(word) for word in candidate_words}
    best_index = 0
    best_score = -1
    for index, row in enumerate(rows[:30]):
        headers = {normalize_header(cell) for cell in row if str(cell).strip()}
        score = len(headers & normalized_candidates)
        if score > best_score:
            best_score = score
            best_index = index
    return best_index


def detect_column(headers: list[str], candidates: Iterable[str], explicit: str | None = None) -> int | None:
    normalized = [normalize_header(header) for header in headers]
    if explicit:
        explicit_key = normalize_header(explicit)
        for index, header in enumerate(normalized):
            if header == explicit_key:
                return index
        raise ValueError(f"找不到指定列：{explicit}")
    for candidate in candidates:
        key = normalize_header(candidate)
        for index, header in enumerate(normalized):
            if header == key:
                return index
    for candidate in candidates:
        key = normalize_header(candidate)
        for index, header in enumerate(normalized):
            if key and key in header:
                return index
    return None


def parse_money(value: object) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    text = text.replace(",", "").replace("，", "").replace("￥", "").replace("¥", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group()) if match else 0.0


def get_cell(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return row[index]


def calculate(sheets: dict[str, list[list[str]]], sheet_name: str | None, club_col: str | None, player_col: str | None, player_name_col: str | None, profit_col: str | None, status_col: str | None, include_status: set[str] | None) -> CalculationResult:
    if not sheets:
        raise ValueError("Excel 中没有可读取的工作表")
    if sheet_name:
        if sheet_name not in sheets:
            raise ValueError(f"找不到工作表：{sheet_name}。可用工作表：{', '.join(sheets)}")
        selected_name = sheet_name
    else:
        selected_name = next(iter(sheets))
    rows = sheets[selected_name]
    if not rows:
        raise ValueError(f"工作表 {selected_name} 没有数据")

    header_index = find_header_row(rows)
    headers = rows[header_index]
    data_rows = rows[header_index + 1:]

    club_idx = detect_column(headers, CLUB_AMOUNT_CANDIDATES, club_col)
    player_idx = detect_column(headers, PLAYER_AMOUNT_CANDIDATES, player_col)
    player_name_idx = detect_column(headers, PLAYER_NAME_CANDIDATES, player_name_col)
    profit_idx = detect_column(headers, PROFIT_CANDIDATES, profit_col)
    status_idx = detect_column(headers, STATUS_CANDIDATES, status_col)

    if club_idx is None:
        raise ValueError("未识别到俱乐部收款列，请指定俱乐部收款列表头名")
    if player_idx is None:
        raise ValueError("未识别到打手金额列，请指定打手金额列表头名")
    if include_status is not None and status_idx is None:
        raise ValueError("设置了只计算指定状态，但未识别到状态列，请指定状态列表头名")

    club_received = 0.0
    total_player_payout = 0.0
    explicit_profit = 0.0
    player_payouts: dict[str, float] = defaultdict(float)
    counted_rows = 0

    for row in data_rows:
        if not any(str(cell).strip() for cell in row):
            continue
        if include_status is not None:
            status = get_cell(row, status_idx).strip()
            if status not in include_status:
                continue
        counted_rows += 1
        club_amount = parse_money(get_cell(row, club_idx))
        player_amount = parse_money(get_cell(row, player_idx))
        player_name = get_cell(row, player_name_idx).strip() or "未填写打手"
        club_received += club_amount
        total_player_payout += player_amount
        player_payouts[player_name] += player_amount
        if profit_idx is not None:
            explicit_profit += parse_money(get_cell(row, profit_idx))

    detected = {
        "俱乐部收款列": headers[club_idx] if club_idx < len(headers) else None,
        "打手金额列": headers[player_idx] if player_idx < len(headers) else None,
        "打手姓名列": headers[player_name_idx] if player_name_idx is not None and player_name_idx < len(headers) else None,
        "俱乐部收益列": headers[profit_idx] if profit_idx is not None and profit_idx < len(headers) else None,
        "状态列": headers[status_idx] if status_idx is not None and status_idx < len(headers) else None,
    }
    return CalculationResult(
        sheet_name=selected_name,
        row_count=counted_rows,
        club_received=club_received,
        total_player_payout=total_player_payout,
        club_profit=explicit_profit if profit_idx is not None else club_received - total_player_payout,
        player_payouts=dict(sorted(player_payouts.items(), key=lambda item: item[0])),
        detected_columns=detected,
    )


def money(value: float) -> str:
    return f"{value:.2f}"


def write_outputs(result: CalculationResult, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / "club_calculation_summary.csv"
    players_path = output_dir / "player_payouts.csv"
    with summary_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["项目", "金额/内容"])
        writer.writerow(["工作表", result.sheet_name])
        writer.writerow(["参与计算行数", result.row_count])
        writer.writerow(["俱乐部收到的钱", money(result.club_received)])
        writer.writerow(["打手收到的钱合计", money(result.total_player_payout)])
        writer.writerow(["俱乐部收益", money(result.club_profit)])
        writer.writerow([])
        writer.writerow(["自动识别列", "表头"])
        for key, value in result.detected_columns.items():
            writer.writerow([key, value or "未识别/未使用"])
    with players_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["打手", "收到的钱"])
        for player, amount in result.player_payouts.items():
            writer.writerow([player, money(amount)])


def _column_name(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(ord("A") + rem) + name
    return name


def _sheet_xml(rows: list[list[object]]) -> str:
    xml_rows: list[str] = []
    for r_index, row in enumerate(rows, start=1):
        cells: list[str] = []
        for c_index, value in enumerate(row, start=1):
            ref = f"{_column_name(c_index - 1)}{r_index}"
            if isinstance(value, int | float) and not isinstance(value, bool):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>')
        xml_rows.append(f'<row r="{r_index}">{"".join(cells)}</row>')
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + "".join(xml_rows) + '</sheetData></worksheet>'


def write_result_xlsx(result: CalculationResult, source_filename: str | None = None) -> bytes:
    """生成包含“汇总”和“打手明细”的 .xlsx 内容。只使用标准库，供前端接口导出。"""
    summary: list[list[object]] = [
        ["项目", "金额/内容"],
        ["原文件", source_filename or ""],
        ["工作表", result.sheet_name],
        ["参与计算行数", result.row_count],
        ["俱乐部收到的钱", round(result.club_received, 2)],
        ["打手收到的钱合计", round(result.total_player_payout, 2)],
        ["俱乐部收益", round(result.club_profit, 2)],
        [],
        ["自动识别列", "表头"],
    ]
    summary.extend([[key, value or "未识别/未使用"] for key, value in result.detected_columns.items()])
    players: list[list[object]] = [["打手", "收到的钱"]]
    players.extend([[player, round(amount, 2)] for player, amount in result.player_payouts.items()])

    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="汇总" sheetId="1" r:id="rId1"/><sheet name="打手明细" sheetId="2" r:id="rId2"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": _sheet_xml(summary),
        "xl/worksheets/sheet2.xml": _sheet_xml(players),
    }
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buffer.getvalue()


def print_result(result: CalculationResult, output_dir: Path) -> None:
    print("\n计算完成")
    print(f"工作表：{result.sheet_name}")
    print(f"参与计算行数：{result.row_count}")
    print(f"俱乐部收到的钱：{money(result.club_received)}")
    print(f"打手收到的钱合计：{money(result.total_player_payout)}")
    print(f"俱乐部收益：{money(result.club_profit)}")
    print("\n打手分别收到的钱：")
    for player, amount in result.player_payouts.items():
        print(f"- {player}: {money(amount)}")
    print("\n识别到的列：")
    for key, value in result.detected_columns.items():
        print(f"- {key}: {value or '未识别/未使用'}")
    print(f"\n已生成结果文件：{output_dir / 'club_calculation_summary.csv'}")
    print(f"已生成结果文件：{output_dir / 'player_payouts.csv'}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="导入 .xlsx 后计算俱乐部收款、收益和打手分别收款")
    parser.add_argument("xlsx", help="要计算的 .xlsx 文件路径")
    parser.add_argument("--sheet", help="工作表名称；不填则使用第一个工作表")
    parser.add_argument("--output-dir", default="calculation_results", help="结果输出目录，默认 calculation_results")
    parser.add_argument("--club-col", help="俱乐部收款列表头名")
    parser.add_argument("--player-col", help="打手金额列表头名")
    parser.add_argument("--player-name-col", help="打手姓名列表头名")
    parser.add_argument("--profit-col", help="俱乐部收益列表头名；不填则自动识别，识别不到就用收款减打手金额")
    parser.add_argument("--status-col", help="状态列表头名")
    parser.add_argument("--include-status", nargs="+", help="只计算指定状态，例如 --include-status 已完成 已结算；不填则计算所有非空数据行")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    xlsx_path = Path(args.xlsx).expanduser().resolve()
    if not xlsx_path.exists():
        print(f"文件不存在：{xlsx_path}", file=sys.stderr)
        return 2
    try:
        sheets = load_xlsx(xlsx_path)
        result = calculate(sheets, args.sheet, args.club_col, args.player_col, args.player_name_col, args.profit_col, args.status_col, set(args.include_status) if args.include_status else None)
        output_dir = Path(args.output_dir).expanduser().resolve()
        write_outputs(result, output_dir)
        print_result(result, output_dir)
        return 0
    except Exception as exc:
        print(f"计算失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
