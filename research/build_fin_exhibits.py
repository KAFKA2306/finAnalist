from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
import hashlib
import json
from pathlib import Path
import re
from typing import Any

BUILDER_VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "research/financial-statements"
DEFAULT_OUTPUT = ROOT / "api/v1/financial-statements"

ROLE_TAG_RE = re.compile(r"<!--\s*fin:role=([A-Za-z0-9_-]+)\s*-->")
INT_CELL_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)$")
LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
POINT_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
RANGE_FULL_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s*(?:〜|~|\.\.|/)\s*(\d{4})-(\d{2})-(\d{2})$")
RANGE_SHORT_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s*(?:〜|~)\s*(\d{2})-(\d{2})$")

PL_ROLES = {"revenue", "component", "subtotal", "profit"}
BS_ROLES = {"assets", "liabilities", "equity", "mezzanine"}
CF_ROLES = {"opening", "operating", "investing", "financing", "other", "closing"}
ALL_ROLES = PL_ROLES | BS_ROLES | CF_ROLES | {"detail"}

CURRENCY_HINTS = (
    (("百万ドル", "USD M", "USD_M", "USD"), ("USD", "USD M")),
    (("億円", "JPY"), ("JPY", "億円")),
    (("EUR", "ユーロ"), ("EUR", "EUR M")),
    (("GBP", "ポンド"), ("GBP", "GBP M")),
    (("CNY", "人民元"), ("CNY", "CNY M")),
)


@dataclass(frozen=True)
class PeriodSpec:
    raw: str
    kind: str  # "point" | "range"
    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def to_dict(self) -> dict[str, str]:
        return {
            "raw": self.raw,
            "kind": self.kind,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
        }


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_if_changed(path: Path, payload: Any) -> bool:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    encoded = text.encode("utf-8")
    if path.exists() and path.read_bytes() == encoded:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded)
    return True


def parse_period(raw: str) -> tuple[PeriodSpec | None, str | None]:
    text = raw.strip()
    if m := POINT_DATE_RE.match(text):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return PeriodSpec(raw=text, kind="point", start=d, end=d), None
        except ValueError as exc:
            return None, f"invalid ISO date '{text}': {exc}"
    if m := RANGE_FULL_RE.match(text):
        try:
            s = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            e = date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
        except ValueError as exc:
            return None, f"invalid ISO date range '{text}': {exc}"
        if e < s:
            return None, f"period end precedes start in '{text}'"
        return PeriodSpec(raw=text, kind="range", start=s, end=e), None
    if m := RANGE_SHORT_RE.match(text):
        try:
            y = int(m.group(1))
            s = date(y, int(m.group(2)), int(m.group(3)))
            e = date(y, int(m.group(4)), int(m.group(5)))
        except ValueError as exc:
            return None, f"invalid ISO date range '{text}': {exc}"
        if e < s:
            return None, f"period end precedes start in '{text}'"
        return PeriodSpec(raw=text, kind="range", start=s, end=e), None
    return None, f"non-ISO period header '{text}'"


def parse_int_cell(raw: str) -> tuple[int | None, bool, str | None]:
    text = raw.strip()
    if text == "—":
        return None, True, None
    if not INT_CELL_RE.match(text):
        return None, False, f"invalid numeric value '{text}' (expected signed integer or '—')"
    return int(text.replace(",", "")), False, None


def infer_currency_and_unit(unit_label: str) -> tuple[str | None, str | None]:
    upper = unit_label.upper()
    for tokens, mapped in CURRENCY_HINTS:
        if any(tok.upper() in upper for tok in tokens):
            return mapped
    return None, None


def parse_links(text: str, doc_dir_rel: str = "") -> list[dict[str, str]]:
    out = []
    for m in LINK_RE.finditer(text):
        href = m.group(2)
        if not href.startswith(("http://", "https://")) and doc_dir_rel:
            href = f"https://github.com/KAFKA2306/finAnalist/blob/main/{doc_dir_rel}/{href.lstrip('./')}"
        out.append({"label": m.group(1), "url": href, "raw_href": m.group(2)})
    return out


def parse_source_line(line: str, doc_dir_rel: str = "") -> dict[str, Any]:
    body = re.sub(r"^出典[:：]\s*", "", line.strip())
    links = parse_links(body, doc_dir_rel)
    plain = LINK_RE.sub(lambda m: m.group(1), body).strip()
    return {
        "label": links[0]["label"] if links else plain,
        "url": links[0]["url"] if links else None,
        "links": links,
        "raw": body,
    }


def split_gfm_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c) for c in cells)


def classify_heading(heading: str) -> str | None:
    low = heading.lower()
    if "(pl)" in low or "損益計算書" in heading or "income statement" in low or "statements of operations" in low:
        return "PL"
    if "(bs)" in low or "貸借対照表" in heading or "balance sheet" in low:
        return "BS"
    if "(cf)" in low or "キャッシュフロー" in heading or "cash flow" in low:
        return "CF"
    return None


def infer_statement_kind(rows: list[dict[str, Any]], heading_hint: str | None) -> tuple[str | None, dict[str, str] | None]:
    roles = {r["role"] for r in rows if r["role"] and r["role"] != "detail"}
    unknown = [r["role"] for r in rows if r["role"] and r["role"] not in ALL_ROLES]
    if unknown:
        return heading_hint, {"code": "unknown_role", "message": f"Unknown fin:role '{unknown[0]}'."}
    matched = [
        kind
        for kind, allowed in (("PL", PL_ROLES), ("BS", BS_ROLES), ("CF", CF_ROLES))
        if roles & allowed
    ]
    if len(matched) > 1:
        return heading_hint, {"code": "role_statement_mismatch", "message": f"Mixed statement roles in one table: {sorted(roles)}."}
    inferred = matched[0] if matched else heading_hint
    if heading_hint and inferred and heading_hint != inferred:
        return inferred, {"code": "role_statement_mismatch", "message": f"Table roles {sorted(roles)} do not match heading '{heading_hint}'."}
    return inferred, None


def detect_currency_or_scope_conflict(text: str, meta_currency: str | None, meta_scope: str | None) -> dict[str, str] | None:
    if meta_currency == "USD" and ("億円" in text or "EUR" in text or "ユーロ" in text):
        return {"code": "currency_unit_mismatch", "message": f"Conflicting currency/unit mention against {meta_currency}: '{text}'."}
    if meta_currency == "JPY" and ("百万ドル" in text or "USD" in text):
        return {"code": "currency_unit_mismatch", "message": f"Conflicting currency/unit mention against {meta_currency}: '{text}'."}
    if meta_scope == "連結" and ("単体" in text or "Standalone" in text):
        return {"code": "scope_standard_mismatch", "message": f"Conflicting consolidation scope mention against {meta_scope}: '{text}'."}
    if meta_scope == "単体" and ("連結" in text or "Consolidated" in text):
        return {"code": "scope_standard_mismatch", "message": f"Conflicting consolidation scope mention against {meta_scope}: '{text}'."}
    return None


def parse_markdown_document(path: Path, raw_text: str) -> dict[str, Any]:
    doc_dir_rel = (path.parent.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else "research/financial-statements")
    lines = raw_text.splitlines()
    title = path.stem
    meta_raw: str | None = None
    summary: list[dict[str, Any]] = []
    tables_parsed: list[dict[str, Any]] = []
    last_heading: str | None = None

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        if line.startswith("# ") and title == path.stem:
            title = line[2:].strip()
            i += 1
            continue
        if line.startswith("##"):
            last_heading = line.lstrip("#").strip()
            i += 1
            continue
        if meta_raw is None and "｜" in line and not line.startswith("|"):
            meta_raw = line
            i += 1
            continue
        if line.startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
            header_cells = split_gfm_row(line)
            sep_cells = split_gfm_row(lines[i + 1])
            if is_separator_row(sep_cells):
                i += 2
                raw_rows: list[list[str]] = []
                while i < len(lines) and lines[i].strip().startswith("|"):
                    raw_rows.append(split_gfm_row(lines[i]))
                    i += 1
                source: dict[str, Any] | None = None
                while i < len(lines) and not lines[i].strip():
                    i += 1
                if i < len(lines) and re.match(r"^出典[:：]", lines[i].strip()):
                    source = parse_source_line(lines[i].strip(), doc_dir_rel)
                    i += 1
                tables_parsed.append(
                    {
                        "heading": last_heading,
                        "header": header_cells,
                        "raw_rows": raw_rows,
                        "source": source,
                    }
                )
                continue
        if not line.startswith("#") and not re.match(r"^出典[:：]", line):
            summary.append({"text": line, "links": parse_links(line, doc_dir_rel)})
        i += 1

    meta_parts = [p.strip() for p in (meta_raw or "").split("｜") if p.strip()]
    company = meta_parts[0] if len(meta_parts) >= 1 else title
    period_label = meta_parts[1] if len(meta_parts) >= 2 else ""
    consolidation_scope = meta_parts[2] if len(meta_parts) >= 3 else ""
    accounting_standard = meta_parts[3] if len(meta_parts) >= 4 else ""
    unit_label = meta_parts[4] if len(meta_parts) >= 5 else ""
    currency, unit_code = infer_currency_and_unit(unit_label)
    unaudited = ("未監査" in raw_text) or ("unaudited" in raw_text.lower())

    metadata = {
        "company": company,
        "period_label": period_label,
        "consolidation_scope": consolidation_scope,
        "accounting_standard": accounting_standard,
        "currency": currency,
        "unit": unit_code,
        "unit_label": unit_label,
        "raw": meta_raw,
        "unaudited": unaudited,
        "valid": len(meta_parts) >= 5 and bool(currency and unit_code),
    }

    statements: dict[str, dict[str, Any]] = {}
    statement_errors: dict[str, dict[str, str]] = {}

    for tbl in tables_parsed:
        header = tbl["header"]
        heading = tbl["heading"] or ""
        heading_hint = classify_heading(heading)
        if len(header) != 3:
            key = heading_hint or f"TABLE_{len(statements) + 1}"
            statement_errors[key] = {
                "code": "invalid_table_columns",
                "message": f"Expected 3 columns (item, current, comparison), got {len(header)}.",
            }
            continue

        curr_period, curr_err = parse_period(header[1])
        comp_period, comp_err = parse_period(header[2])

        rows_out: list[dict[str, Any]] = []
        row_error: dict[str, str] | None = None
        last_parent_idx: int | None = None
        details_by_parent: dict[int, int] = {}

        for idx, cells in enumerate(tbl["raw_rows"]):
            if len(cells) != 3:
                row_error = {"code": "invalid_row_columns", "message": f"Row {idx + 1} has {len(cells)} cells instead of 3."}
                break
            raw_item, raw_curr, raw_comp = cells
            roles_found = ROLE_TAG_RE.findall(raw_item)
            if not roles_found:
                row_error = {"code": "missing_role", "message": f"Row '{raw_item}' is missing <!-- fin:role=... -->."}
            elif len(roles_found) > 1 and row_error is None:
                row_error = {"code": "duplicate_role_tag", "message": f"Row '{raw_item}' defines multiple fin:role tags."}
            role = roles_found[0] if roles_found else None
            label_clean = ROLE_TAG_RE.sub("", raw_item).strip()
            is_detail = role == "detail" or label_clean.startswith("&emsp;")
            display_label = re.sub(r"^(?:&emsp;|\u2003)+\s*", "", label_clean).strip()

            if role == "detail" and last_parent_idx is None and row_error is None:
                row_error = {"code": "orphan_detail", "message": f"Detail row '{display_label}' has no parent row."}

            curr_val, _, curr_num_err = parse_int_cell(raw_curr)
            comp_val, _, comp_num_err = parse_int_cell(raw_comp)
            if (curr_num_err or comp_num_err) and row_error is None:
                row_error = {"code": "invalid_numeric_cell", "message": curr_num_err or comp_num_err or ""}

            parent_idx = last_parent_idx if role == "detail" else None
            if role == "detail" and parent_idx is not None:
                details_by_parent[parent_idx] = details_by_parent.get(parent_idx, 0) + 1
                if details_by_parent[parent_idx] > 1 and row_error is None:
                    row_error = {
                        "code": "too_many_details",
                        "message": f"Parent row '{rows_out[parent_idx]['label']}' has more than one detail row.",
                    }
            if role != "detail":
                last_parent_idx = idx

            rows_out.append(
                {
                    "label": display_label,
                    "raw_label": label_clean,
                    "role": role,
                    "is_detail": is_detail,
                    "parent_index": parent_idx,
                    "current": curr_val,
                    "current_raw": raw_curr,
                    "comparison": comp_val,
                    "comparison_raw": raw_comp,
                }
            )

        kind, kind_err = infer_statement_kind(rows_out, heading_hint)
        key = kind or heading_hint or f"TABLE_{len(statements) + 1}"

        if key in statements:
            statement_errors[key] = {
                "code": "duplicate_statement",
                "message": f"Duplicate {key} statement table in document.",
            }
            continue

        conflict_err = detect_currency_or_scope_conflict(
            " ".join([heading, header[0], (tbl["source"] or {}).get("raw", "")]),
            currency,
            consolidation_scope,
        )

        period_err_msg = curr_err or comp_err
        if not period_err_msg and curr_period and comp_period:
            if curr_period.kind != comp_period.kind:
                period_err_msg = f"Mismatched period types: '{curr_period.raw}' vs '{comp_period.raw}'."
            elif curr_period.end <= comp_period.end or (
                curr_period.kind == "range" and curr_period.start <= comp_period.start
            ):
                period_err_msg = (
                    f"Comparison column '{comp_period.raw}' must precede current column '{curr_period.raw}'."
                )
            elif curr_period.kind == "range" and abs(curr_period.days - comp_period.days) > 2:
                period_err_msg = (
                    f"Comparison range length ({comp_period.days}d) mismatches current ({curr_period.days}d)."
                )

        first_err = (
            kind_err
            or row_error
            or ({"code": "row_count", "message": f"Statement tables must contain 5 to 7 data rows; found {len(rows_out)}."} if not 5 <= len(rows_out) <= 7 else None)
            or conflict_err
            or ({"code": "period_mismatch", "message": period_err_msg} if period_err_msg else None)
        )
        if first_err:
            statement_errors[key] = first_err

        statements[key] = {
            "kind": key,
            "heading": heading or key,
            "columns": {
                "item": ROLE_TAG_RE.sub("", header[0]).strip(),
                "current": header[1],
                "comparison": header[2],
            },
            "periods": {
                "current": curr_period.to_dict() if curr_period else {"raw": header[1], "kind": "invalid"},
                "comparison": comp_period.to_dict() if comp_period else {"raw": header[2], "kind": "invalid"},
            },
            "rows": rows_out,
            "source": tbl["source"],
        }

    exhibits = compute_exhibits(metadata, statements, statement_errors)

    return {
        "schema_version": 1,
        "id": path.stem,
        "source_file": path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name,
        "title": title,
        "metadata": metadata,
        "summary": summary,
        "statements": statements,
        "exhibits": exhibits,
    }


def fail_exhibit(
    exhibit_id: str,
    number: int,
    title: str,
    statement: str,
    code: str,
    message: str,
    source: dict[str, Any] | None = None,
    unit: str | None = None,
    currency: str | None = None,
) -> dict[str, Any]:
    return {
        "id": exhibit_id,
        "number": number,
        "title": title,
        "statement": statement,
        "status": "error",
        "error": {"code": code, "message": message},
        "unit": unit,
        "currency": currency,
        "source": source,
    }


def require_unique_role(rows: list[dict[str, Any]], role: str) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    matches = [r for r in rows if r["role"] == role]
    if not matches:
        return None, {"code": "missing_required_role", "message": f"Missing required role '{role}'."}
    if len(matches) > 1:
        return None, {"code": "duplicate_required_role", "message": f"Duplicate required role '{role}' ({len(matches)} rows)."}
    row = matches[0]
    if row["current"] is None or row["comparison"] is None:
        return None, {"code": "missing_required_value", "message": f"Missing numeric value in required '{role}' row '{row['label']}'."}
    return row, None


def compute_waterfall_bars(
    opening_label: str,
    opening_short: str,
    opening_val: int,
    steps: list[dict[str, Any]],
    difference: int,
    closing_label: str,
    closing_short: str,
    closing_val: int,
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = [
        {
            "key": "opening",
            "label": opening_label,
            "short_label": opening_short,
            "kind": "total",
            "delta": opening_val,
            "start": 0,
            "end": opening_val,
        }
    ]
    running = opening_val
    for idx, step in enumerate(steps):
        delta = int(step["delta"])
        nxt = running + delta
        bars.append(
            {
                "key": f"step_{idx}",
                "label": step["label"],
                "short_label": step["short_label"],
                "kind": "positive" if delta >= 0 else "negative",
                "delta": delta,
                "start": running,
                "end": nxt,
                **{k: v for k, v in step.items() if k not in {"label", "short_label", "delta"}},
            }
        )
        running = nxt
    if difference != 0:
        nxt = running + difference
        bars.append(
            {
                "key": "difference",
                "label": "Difference",
                "short_label": "Difference",
                "kind": "difference",
                "delta": difference,
                "start": running,
                "end": nxt,
            }
        )
        running = nxt
    bars.append(
        {
            "key": "closing",
            "label": closing_label,
            "short_label": closing_short,
            "kind": "total",
            "delta": closing_val,
            "start": 0,
            "end": closing_val,
        }
    )
    return bars


def compute_exhibits(
    metadata: dict[str, Any],
    statements: dict[str, dict[str, Any]],
    statement_errors: dict[str, dict[str, str]],
) -> dict[str, Any]:
    currency = metadata.get("currency")
    unit = metadata.get("unit")
    meta_err = (
        None
        if metadata.get("valid")
        else {"code": "missing_metadata", "message": "Metadata line must include company｜period｜scope｜standard｜currency/unit."}
    )

    pl = statements.get("PL")
    bs = statements.get("BS")
    cf = statements.get("CF")

    pl_curr = pl["periods"]["current"] if pl else None
    pl_comp = pl["periods"]["comparison"] if pl else None

    # Exhibit 1: current-period PL Profit Waterfall
    if meta_err:
        ex1 = fail_exhibit("exhibit1", 1, "Exhibit 1: Net income", "PL", meta_err["code"], meta_err["message"], pl.get("source") if pl else None, unit, currency)
    elif not pl:
        ex1 = fail_exhibit("exhibit1", 1, "Exhibit 1: Net income", "PL", "missing_statement", "PL statement table is missing.")
    elif "PL" in statement_errors:
        err = statement_errors["PL"]
        ex1 = fail_exhibit("exhibit1", 1, "Exhibit 1: Net income", "PL", err["code"], err["message"], pl.get("source"), unit, currency)
    elif pl_curr["kind"] != "range" or pl_comp["kind"] != "range":
        ex1 = fail_exhibit("exhibit1", 1, "Exhibit 1: Net income", "PL", "period_mismatch", "PL periods must be ISO date ranges.", pl.get("source"), unit, currency)
    else:
        revenue_row, err_revenue = require_unique_role(pl["rows"], "revenue")
        profit_row, err_profit = require_unique_role(pl["rows"], "profit")
        err = err_revenue or err_profit
        profit_title = f"Exhibit 1: {profit_row['label']}" if profit_row else "Exhibit 1: Net income"
        if err:
            ex1 = fail_exhibit("exhibit1", 1, profit_title, "PL", err["code"], err["message"], pl.get("source"), unit, currency)
        else:
            components = [r for r in pl["rows"] if r["role"] == "component"]
            if not components:
                ex1 = fail_exhibit("exhibit1", 1, profit_title, "PL", "missing_components", "PL requires at least one component row.", pl.get("source"), unit, currency)
            elif any(r["current"] is None or r["comparison"] is None for r in components):
                missing_lbl = next(r["label"] for r in components if r["current"] is None or r["comparison"] is None)
                ex1 = fail_exhibit("exhibit1", 1, profit_title, "PL", "missing_required_value", f"Missing numeric value in PL component '{missing_lbl}'.", pl.get("source"), unit, currency)
            else:
                curr_profit = int(profit_row["current"])
                steps = [
                    {
                        "label": r["label"],
                        "short_label": r["label"],
                        "delta": int(r["current"]),
                        "current": int(r["current"]),
                        "comparison": int(r["comparison"]),
                    }
                    for r in components
                ]
                revenue_value = int(revenue_row["current"])
                diff = curr_profit - revenue_value - sum(s["delta"] for s in steps)
                bars = compute_waterfall_bars(
                    f"{pl_curr['raw']} {revenue_row['label']}",
                    revenue_row["label"],
                    revenue_value,
                    steps,
                    diff,
                    f"{pl_curr['raw']} {profit_row['label']}",
                    pl_curr["raw"],
                    curr_profit,
                )
                ex1 = {
                    "id": "exhibit1",
                    "number": 1,
                    "title": profit_title,
                    "statement": "PL",
                    "status": "ok",
                    "error": None,
                    "unit": unit,
                    "currency": currency,
                    "source": pl.get("source"),
                    "current_period": pl_curr["raw"],
                    "comparison_period": pl_comp["raw"],
                    "revenue_label": revenue_row["label"],
                    "profit_label": profit_row["label"],
                    "difference": diff,
                    "bars": bars,
                }

    # Exhibit 2: Balance Sheet
    if meta_err:
        ex2 = fail_exhibit("exhibit2", 2, "Exhibit 2: Balance sheet", "BS", meta_err["code"], meta_err["message"], bs.get("source") if bs else None, unit, currency)
    elif not bs:
        ex2 = fail_exhibit("exhibit2", 2, "Exhibit 2: Balance sheet", "BS", "missing_statement", "BS statement table is missing.")
    elif "BS" in statement_errors:
        err = statement_errors["BS"]
        ex2 = fail_exhibit("exhibit2", 2, "Exhibit 2: Balance sheet", "BS", err["code"], err["message"], bs.get("source"), unit, currency)
    else:
        bs_curr = bs["periods"]["current"]
        bs_comp = bs["periods"]["comparison"]
        period_err = None
        if bs_curr["kind"] != "point" or bs_comp["kind"] != "point":
            period_err = "BS periods must be ISO point dates (YYYY-MM-DD)."
        elif pl_curr and pl_curr.get("kind") == "range":
            if bs_curr.get("end") != pl_curr.get("end"):
                period_err = f"BS current date '{bs_curr['raw']}' does not match PL period end '{pl_curr['end']}'."
        if period_err:
            ex2 = fail_exhibit("exhibit2", 2, "Exhibit 2: Balance sheet", "BS", "period_mismatch", period_err, bs.get("source"), unit, currency)
        else:
            assets_row, err_a = require_unique_role(bs["rows"], "assets")
            liab_row, err_l = require_unique_role(bs["rows"], "liabilities")
            eq_row, err_e = require_unique_role(bs["rows"], "equity")
            mezz_rows = [r for r in bs["rows"] if r["role"] == "mezzanine"]
            err_m = None
            if any(r["current"] is None or r["comparison"] is None for r in mezz_rows):
                missing_m = next(r["label"] for r in mezz_rows if r["current"] is None or r["comparison"] is None)
                err_m = {"code": "missing_required_value", "message": f"Missing numeric value in BS mezzanine '{missing_m}'."}
            bs_err = err_a or err_l or err_e or err_m
            if bs_err:
                ex2 = fail_exhibit("exhibit2", 2, "Exhibit 2: Balance sheet", "BS", bs_err["code"], bs_err["message"], bs.get("source"), unit, currency)
            else:
                periods_out: list[dict[str, Any]] = []
                for col_key, p_spec, is_curr in (("comparison", bs_comp, False), ("current", bs_curr, True)):
                    a_val = int(assets_row[col_key])
                    l_val = int(liab_row[col_key])
                    e_val = int(eq_row[col_key])
                    m_list = [{"label": r["label"], "value": int(r[col_key])} for r in mezz_rows]
                    m_sum = sum(item["value"] for item in m_list)
                    diff = a_val - l_val - e_val - m_sum

                    segments_raw = [
                        {"role": "liabilities", "label": liab_row["label"], "value": l_val},
                        *[{"role": "mezzanine", "label": item["label"], "value": item["value"]} for item in m_list],
                        {"role": "equity", "label": eq_row["label"], "value": e_val},
                    ]
                    if diff != 0:
                        segments_raw.append({"role": "difference", "label": "Difference", "value": diff})

                    pos_cursor = 0
                    neg_cursor = 0
                    segments = []
                    for seg in segments_raw:
                        val = seg["value"]
                        if val >= 0:
                            start, end = pos_cursor, pos_cursor + val
                            pos_cursor = end
                        else:
                            start, end = neg_cursor + val, neg_cursor
                            neg_cursor = start
                        segments.append({**seg, "start": start, "end": end})

                    periods_out.append(
                        {
                            "period": p_spec["raw"],
                            "is_current": is_curr,
                            "assets": a_val,
                            "assets_label": assets_row["label"],
                            "liabilities": l_val,
                            "mezzanine": m_list,
                            "equity": e_val,
                            "difference": diff,
                            "signed_total_claims": l_val + m_sum + e_val + diff,
                            "positive_stack_top": pos_cursor,
                            "negative_stack_bottom": neg_cursor,
                            "segments": segments,
                        }
                    )

                ex2 = {
                    "id": "exhibit2",
                    "number": 2,
                    "title": "Exhibit 2: Balance sheet",
                    "statement": "BS",
                    "status": "ok",
                    "error": None,
                    "unit": unit,
                    "currency": currency,
                    "source": bs.get("source"),
                    "periods": periods_out,
                    "has_nonzero_difference": any(p["difference"] != 0 for p in periods_out),
                }

    # Exhibit 3: Cash Flow Waterfall
    if meta_err:
        ex3 = fail_exhibit("exhibit3", 3, "Exhibit 3: Cash flow", "CF", meta_err["code"], meta_err["message"], cf.get("source") if cf else None, unit, currency)
    elif not cf:
        ex3 = fail_exhibit("exhibit3", 3, "Exhibit 3: Cash flow", "CF", "missing_statement", "CF statement table is missing.")
    elif "CF" in statement_errors:
        err = statement_errors["CF"]
        ex3 = fail_exhibit("exhibit3", 3, "Exhibit 3: Cash flow", "CF", err["code"], err["message"], cf.get("source"), unit, currency)
    else:
        cf_curr = cf["periods"]["current"]
        cf_comp = cf["periods"]["comparison"]
        period_err = None
        if cf_curr["kind"] != "range" or cf_comp["kind"] != "range":
            period_err = "CF periods must be ISO date ranges."
        elif pl_curr and pl_comp and pl_curr.get("kind") == "range" and pl_comp.get("kind") == "range":
            if (cf_curr["start"], cf_curr["end"]) != (pl_curr.get("start"), pl_curr.get("end")) or (
                cf_comp["start"], cf_comp["end"]
            ) != (pl_comp.get("start"), pl_comp.get("end")):
                period_err = (
                    f"CF periods ({cf_curr['raw']}, {cf_comp['raw']}) do not match PL periods ({pl_curr['raw']}, {pl_comp['raw']})."
                )
        if period_err:
            ex3 = fail_exhibit("exhibit3", 3, "Exhibit 3: Cash flow", "CF", "period_mismatch", period_err, cf.get("source"), unit, currency)
        else:
            opening_row, err_op = require_unique_role(cf["rows"], "opening")
            oper_row, err_o = require_unique_role(cf["rows"], "operating")
            inv_row, err_i = require_unique_role(cf["rows"], "investing")
            fin_row, err_f = require_unique_role(cf["rows"], "financing")
            close_row, err_c = require_unique_role(cf["rows"], "closing")
            other_rows = [r for r in cf["rows"] if r["role"] == "other"]
            err_other = None
            if any(r["current"] is None or r["comparison"] is None for r in other_rows):
                missing_ot = next(r["label"] for r in other_rows if r["current"] is None or r["comparison"] is None)
                err_other = {"code": "missing_required_value", "message": f"Missing numeric value in CF other '{missing_ot}'."}
            cf_err = err_op or err_o or err_i or err_f or err_c or err_other
            if cf_err:
                ex3 = fail_exhibit("exhibit3", 3, "Exhibit 3: Cash flow", "CF", cf_err["code"], cf_err["message"], cf.get("source"), unit, currency)
            else:
                bridges: dict[str, Any] = {}
                for col_key, p_spec in (("current", cf_curr), ("comparison", cf_comp)):
                    op_val = int(opening_row[col_key])
                    cl_val = int(close_row[col_key])
                    flow_rows = [oper_row, inv_row, fin_row, *other_rows]
                    steps = [
                        {
                            "label": r["label"],
                            "short_label": r["label"],
                            "delta": int(r[col_key]),
                            "role": r["role"],
                        }
                        for r in flow_rows
                    ]
                    diff = cl_val - op_val - sum(s["delta"] for s in steps)
                    bars = compute_waterfall_bars(
                        opening_row["label"],
                        "期首現金等",
                        op_val,
                        steps,
                        diff,
                        close_row["label"],
                        "期末現金等",
                        cl_val,
                    )
                    bridges[col_key] = {
                        "period": p_spec["raw"],
                        "opening": op_val,
                        "closing": cl_val,
                        "difference": diff,
                        "bars": bars,
                    }

                ex3 = {
                    "id": "exhibit3",
                    "number": 3,
                    "title": "Exhibit 3: Cash flow",
                    "statement": "CF",
                    "status": "ok",
                    "error": None,
                    "unit": unit,
                    "currency": currency,
                    "source": cf.get("source"),
                    "current": bridges["current"],
                    "comparison": bridges["comparison"],
                }

    return {"exhibit1": ex1, "exhibit2": ex2, "exhibit3": ex3}


def build_all(input_dir: Path, output_dir: Path, force: bool = False, strict: bool = False) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "manifest.json"
    prev_manifest: dict[str, Any] = {}
    if manifest_path.exists() and not force:
        try:
            prev_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            prev_manifest = {}

    prev_docs: dict[str, dict[str, Any]] = {
        entry["id"]: entry
        for entry in prev_manifest.get("documents", [])
        if isinstance(entry, dict) and "id" in entry
    }

    md_files = sorted(input_dir.glob("*.md"))
    active_ids: set[str] = set()
    doc_summaries: list[dict[str, Any]] = []
    manifest_docs: list[dict[str, Any]] = []
    rebuilt = 0
    cached = 0
    removed = 0
    exhibit_failures: list[str] = []

    for md_path in md_files:
        raw_bytes = md_path.read_bytes()
        raw_text = raw_bytes.decode("utf-8")
        if not ROLE_TAG_RE.search(raw_text):
            continue

        doc_id = md_path.stem
        active_ids.add(doc_id)
        out_path = output_dir / f"{doc_id}.json"
        stat = md_path.stat()
        src_sha = sha256_bytes(raw_bytes)
        prev = prev_docs.get(doc_id)

        can_reuse = (
            not force
            and prev is not None
            and prev_manifest.get("builder_version") == BUILDER_VERSION
            and prev.get("source_sha256") == src_sha
            and prev.get("source_size") == stat.st_size
            and out_path.exists()
            and sha256_bytes(out_path.read_bytes()) == prev.get("output_sha256")
        )

        if can_reuse:
            doc = json.loads(out_path.read_text(encoding="utf-8"))
            cached += 1
        else:
            doc = parse_markdown_document(md_path, raw_text)
            doc["source_sha256"] = src_sha
            write_if_changed(out_path, doc)
            rebuilt += 1

        out_sha = sha256_bytes(out_path.read_bytes())
        ex_statuses = {k: v["status"] for k, v in doc["exhibits"].items()}
        for k, v in doc["exhibits"].items():
            if v["status"] != "ok":
                exhibit_failures.append(f"{doc_id}.{k}: {v['error']}")

        meta = doc["metadata"]
        doc_summaries.append(
            {
                "id": doc_id,
                "path": f"{doc_id}.json",
                "title": doc["title"],
                "company": meta.get("company"),
                "period_label": meta.get("period_label"),
                "consolidation_scope": meta.get("consolidation_scope"),
                "accounting_standard": meta.get("accounting_standard"),
                "currency": meta.get("currency"),
                "unit": meta.get("unit"),
                "unit_label": meta.get("unit_label"),
                "unaudited": bool(meta.get("unaudited")),
                "source_file": doc["source_file"],
                "source_sha256": src_sha,
                "exhibit_statuses": ex_statuses,
            }
        )
        manifest_docs.append(
            {
                "id": doc_id,
                "path": f"{doc_id}.json",
                "source_file": doc["source_file"],
                "source_sha256": src_sha,
                "source_size": stat.st_size,
                "output_sha256": out_sha,
                "builder_version": BUILDER_VERSION,
                "exhibit_statuses": ex_statuses,
            }
        )

    for existing_json in sorted(output_dir.glob("*.json")):
        if existing_json.name in {"index.json", "manifest.json"}:
            continue
        if existing_json.stem not in active_ids:
            existing_json.unlink()
            removed += 1

    index_payload = {
        "schema_version": 1,
        "builder_version": BUILDER_VERSION,
        "statement_count": len(doc_summaries),
        "statements": doc_summaries,
    }
    manifest_payload = {
        "schema_version": 1,
        "builder_version": BUILDER_VERSION,
        "documents": manifest_docs,
    }
    write_if_changed(output_dir / "index.json", index_payload)
    write_if_changed(manifest_path, manifest_payload)

    if strict and exhibit_failures:
        raise SystemExit("Exhibit generation failed in strict mode: " + "; ".join(exhibit_failures))

    return {
        "status": "ok",
        "documents": len(doc_summaries),
        "rebuilt": rebuilt,
        "cached": cached,
        "removed": removed,
        "exhibit_failures": exhibit_failures,
        "output": str(output_dir),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build zero-token Exhibits 1-3 JSON from fin-styler Markdown files.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    result = build_all(args.input, args.output, force=args.force, strict=args.strict)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
