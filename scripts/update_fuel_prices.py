#!/usr/bin/env python3
"""Updates fuel-prices.json with EPDK monthly average and current-month daily fuel prices."""

from __future__ import annotations

import json
import math
import re
import sys
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_PATH = ROOT / "fuel-prices.json"

MONTHLY_URL = "https://www.hakedis.org/endeksler/epdk-akaryakit-bayi-satis-fiyatlari-aylik-ortalama"
DAILY_URL = "https://www.hakedis.org/endeksler/epdk-akaryakit-bayi-satis-fiyatlari"

MONTH_MAP = {
    "OCAK": 1,
    "ŞUBAT": 2,
    "SUBAT": 2,
    "MART": 3,
    "NİSAN": 4,
    "NISAN": 4,
    "MAYIS": 5,
    "HAZİRAN": 6,
    "HAZIRAN": 6,
    "TEMMUZ": 7,
    "AĞUSTOS": 8,
    "AGUSTOS": 8,
    "EYLÜL": 9,
    "EYLUL": 9,
    "EKİM": 10,
    "EKIM": 10,
    "KASIM": 11,
    "ARALIK": 12,
}

MIN_PRICE = 5.0
MAX_PRICE = 300.0


def tr_upper(text: str) -> str:
    return text.replace("i", "İ").replace("ı", "I").upper().strip()


def parse_tr_float(raw: str) -> float | None:
    cleaned = raw.strip().replace("\xa0", "").replace(" ", "")
    if not cleaned:
        return None
    # Handle Turkish decimal comma (e.g., "72,49258" or "1.234,56")
    if "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(val) or not (MIN_PRICE <= val <= MAX_PRICE):
        return None
    return round(val, 5)


class TableCollector(HTMLParser):
    """Collects HTML tables along with nearest preceding heading text."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[tuple[str, list[list[str]]]] = []
        self._in_heading = False
        self._heading_buf: list[str] = []
        self._last_heading = ""
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._cell_buf: list[str] = []
        self._row_buf: list[str] = []
        self._table_rows: list[list[str]] = []
        self._table_heading = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("h1", "h2", "h3", "h4", "strong", "b", "caption", "p"):
            self._in_heading = True
            self._heading_buf = []
        elif tag == "table" and not self._in_table:
            self._in_table = True
            self._table_rows = []
            self._table_heading = self._last_heading
        elif tag == "tr" and self._in_table:
            self._in_row = True
            self._row_buf = []
        elif tag in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("h1", "h2", "h3", "h4", "strong", "b", "caption", "p") and self._in_heading:
            self._in_heading = False
            heading = " ".join("".join(self._heading_buf).split())
            if heading and re.search(r"\b20\d{2}\b", heading):
                self._last_heading = heading
        elif tag in ("td", "th") and self._in_cell:
            self._in_cell = False
            cell = " ".join("".join(self._cell_buf).split())
            self._row_buf.append(cell)
        elif tag == "tr" and self._in_row:
            self._in_row = False
            if any(c.strip() for c in self._row_buf):
                self._table_rows.append(self._row_buf)
        elif tag == "table" and self._in_table:
            self._in_table = False
            if self._table_rows:
                self.tables.append((self._table_heading, self._table_rows))

    def handle_data(self, data: str) -> None:
        if self._in_heading:
            self._heading_buf.append(data)
        if self._in_cell:
            self._cell_buf.append(data)


def fetch_html(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "WattWallet-FuelPriceUpdater/1.0 (+https://erhanefe-com.github.io/wattwallet-privacy/)"
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
    return raw.decode("utf-8", errors="replace")


def is_standard_gasoline(label: str) -> bool:
    u = tr_upper(label)
    return "KURŞUNSUZ" in u and "95" in u and "DİĞER" not in u and "DIGER" not in u


def is_standard_diesel(label: str) -> bool:
    u = tr_upper(label)
    return "MOTORİN" in u and "DİĞER" not in u and "DIGER" not in u


def extract_monthly_prices(html: str) -> dict[str, dict[str, float]]:
    parser = TableCollector()
    parser.feed(html)

    collected: dict[str, dict[str, float]] = {}
    for heading, rows in parser.tables:
        year_match = re.search(r"\b(20\d{2})\b", heading)
        if not year_match:
            continue
        year = int(year_match.group(1))
        if not (2021 <= year <= 2100):
            continue

        # Identify header row with month names
        month_cols: dict[int, int] = {}
        for row in rows[:3]:
            temp: dict[int, int] = {}
            for idx, cell in enumerate(row):
                m = MONTH_MAP.get(tr_upper(cell))
                if m is not None:
                    temp[idx] = m
            if len(temp) >= 6:
                month_cols = temp
                break
        if not month_cols:
            continue

        gas_by_month: dict[int, float] = {}
        diesel_by_month: dict[int, float] = {}
        for row in rows:
            if not row:
                continue
            label = row[0]
            if is_standard_gasoline(label):
                for idx, month in month_cols.items():
                    if idx < len(row):
                        val = parse_tr_float(row[idx])
                        if val is not None:
                            gas_by_month[month] = val
            elif is_standard_diesel(label):
                for idx, month in month_cols.items():
                    if idx < len(row):
                        val = parse_tr_float(row[idx])
                        if val is not None:
                            diesel_by_month[month] = val

        for month in sorted(set(gas_by_month) & set(diesel_by_month)):
            key = f"{year:04d}-{month:02d}"
            collected[key] = {
                "gasoline": gas_by_month[month],
                "diesel": diesel_by_month[month],
            }

    return collected


def extract_daily_estimate(html: str, current_month: str) -> dict[str, object] | None:
    parser = TableCollector()
    parser.feed(html)

    gas: float | None = None
    diesel: float | None = None
    for _, rows in parser.tables:
        for row in rows:
            if len(row) < 2:
                continue
            label = row[0]
            if gas is None and is_standard_gasoline(label):
                gas = parse_tr_float(row[1])
            elif diesel is None and is_standard_diesel(label):
                diesel = parse_tr_float(row[1])
        if gas is not None and diesel is not None:
            return {
                "month": current_month,
                "gasoline": gas,
                "diesel": diesel,
            }
    return None


def main() -> int:
    existing = {}
    if OUTPUT_PATH.exists():
        existing = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))

    merged_monthly: dict[str, dict[str, float]] = dict(existing.get("monthly", {}))
    current_estimate = existing.get("currentEstimate")

    now_utc = datetime.now(timezone.utc)
    now_tr = now_utc.astimezone(ZoneInfo("Europe/Istanbul"))
    current_month = f"{now_tr.year:04d}-{now_tr.month:02d}"

    try:
        monthly_html = fetch_html(MONTHLY_URL)
        parsed_monthly = extract_monthly_prices(monthly_html)
        if not parsed_monthly:
            print("WARNING: No monthly prices parsed from monthly URL.", file=sys.stderr)
        else:
            for key, entry in parsed_monthly.items():
                # Never overwrite finalized months with out-of-range values
                if key < current_month:
                    merged_monthly[key] = entry
    except Exception as exc:
        print(f"WARNING: Monthly fetch failed: {exc}", file=sys.stderr)

    try:
        daily_html = fetch_html(DAILY_URL)
        parsed_daily = extract_daily_estimate(daily_html, current_month)
        if parsed_daily is not None:
            current_estimate = parsed_daily
    except Exception as exc:
        print(f"WARNING: Daily fetch failed: {exc}", file=sys.stderr)

    # Sanity guard: never shrink the finalized history
    old_count = len(existing.get("monthly", {}))
    if len(merged_monthly) < old_count:
        print("ERROR: Refusing to shrink monthly dataset.", file=sys.stderr)
        return 1

    sorted_monthly = {k: merged_monthly[k] for k in sorted(merged_monthly)}
    data_changed = (
        sorted_monthly != existing.get("monthly", {})
        or current_estimate != existing.get("currentEstimate")
    )

    if not data_changed and OUTPUT_PATH.exists():
        print("No fuel price changes detected; leaving fuel-prices.json untouched.")
        return 0

    output = {
        "schemaVersion": 1,
        "updatedAt": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "EPDK Aylık Ortalama Bayi Satış Fiyatları (KDV Dahil, İstanbul Avrupa Yakası)",
        "monthly": sorted_monthly,
    }
    if current_estimate is not None:
        output["currentEstimate"] = current_estimate

    OUTPUT_PATH.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Updated fuel-prices.json: {len(sorted_monthly)} months, currentEstimate={current_estimate}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
