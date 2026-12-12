"""Render the report data as one self-contained HTML page."""

from __future__ import annotations

from html import escape
from typing import Any

from bi_report import charts

CSS = """
.viz-root{color-scheme:light;--surface-1:#fff;--surface-2:#f6f6f6;--text-primary:#191919;--text-secondary:#666;
--grid:#e4e4e4;--series-1:#257de0;--good:#008a17;--critical:#ec4647;font:15px/1.5 system-ui,sans-serif;
background:var(--surface-1);color:var(--text-primary);max-width:960px;margin:0 auto;padding:24px}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--surface-1:#191919;--surface-2:#242424;
--text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#333;--series-1:#338ced;--good:#0aac23;--critical:#eb6263}}
body{margin:0;background:#fff}@media (prefers-color-scheme:dark){body{background:#191919}}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 8px}
.sub{color:var(--text-secondary);margin:0 0 16px}.tiles{display:flex;gap:12px;flex-wrap:wrap}
.tile{background:var(--surface-2);border-radius:8px;padding:12px 16px;min-width:140px}
.tile b{display:block;font-size:26px}.tile span{color:var(--text-secondary);font-size:13px}
.chart{width:100%;height:auto}.bar,.dot{fill:var(--series-1)}.line{fill:none;stroke:var(--series-1);stroke-width:2}
.dot{stroke:var(--surface-1);stroke-width:2}.grid{stroke:var(--grid);stroke-width:1}
.label,.value,.axis{fill:var(--text-secondary);font-size:12px}.label{fill:var(--text-primary)}
.hit{fill:transparent}.mark:hover .bar,.mark:hover .dot{opacity:.8}.mark:hover .hit{fill:var(--surface-2)}
details{margin:6px 0 0}summary{cursor:pointer;color:var(--text-secondary);font-size:13px}
table{border-collapse:collapse;font-size:13px;margin-top:6px}td,th{padding:3px 10px;text-align:right}
td:first-child,th:first-child{text-align:left}th{color:var(--text-secondary);font-weight:600}
tr+tr td{border-top:1px solid var(--grid)}.empty{color:var(--text-secondary)}
footer{color:var(--text-secondary);font-size:12px;margin-top:40px}
"""


def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _table(rows: list[dict[str, Any]], cols: list[str]) -> str:
    if not rows:
        return ""
    head = "".join(f"<th>{escape(c)}</th>" for c in cols)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(r.get(c, '') or ''))}</td>" for c in cols) + "</tr>" for r in rows
    )
    return f"<details><summary>Table view</summary><table><tr>{head}</tr>{body}</table></details>"


def _tile(value: str, label: str) -> str:
    return f'<div class="tile"><b>{escape(value)}</b><span>{escape(label)}</span></div>'


def render(data: dict[str, Any]) -> str:
    q = data["quality"]
    monthly = data["encounters_by_month"]
    payers = data["claims_by_payer"]
    conditions = data["top_conditions"]
    totals = q["totals"]
    rate = q["success_rate"]
    tiles = "".join(
        [
            _tile(f"{totals['PROCESSED']:,}", f"files processed (last {data['days']} days)"),
            _tile(f"{totals['QUARANTINED']:,}", "files quarantined"),
            _tile(f"{totals['FAILED']:,}", "files failed"),
            _tile("—" if rate is None else f"{rate:.1%}", "processed share of finished files"),
            _tile(f"{sum(_num(r['encounters']) for r in monthly):,.0f}", "encounters (gold)"),
        ]
    )
    reasons = list(q["reasons"].items())
    sections = [
        (
            "Encounters per month",
            charts.line(
                [r["month_start"][:7] for r in monthly],
                [_num(r["encounters"]) for r in monthly],
                "Encounters per month",
            ),
            _table(monthly, ["month_start", "encounters", "patients"]),
        ),
        (
            "Claim cost by payer",
            charts.hbar(
                [r["payer_name"] for r in payers],
                [_num(r["total_claim_cost"]) for r in payers],
                "Claim cost by payer",
                " USD",
            ),
            _table(payers, ["payer_name", "encounters", "total_claim_cost", "payer_coverage"]),
        ),
        (
            "Top conditions (patients diagnosed)",
            charts.hbar(
                [r["description"] or r["code"] for r in conditions],
                [_num(r["patients"]) for r in conditions],
                "Top conditions",
            ),
            _table(conditions, ["condition_rank", "description", "patients", "active_patients"]),
        ),
        (
            "Quarantine reasons",
            charts.hbar([k for k, _ in reasons], [float(v) for _, v in reasons], "Quarantine reasons"),
            _table([{"reason": k, "files": v} for k, v in reasons], ["reason", "files"]),
        ),
        (
            "Files finished per day",
            charts.hbar(
                [d["day"] for d in q["days"]],
                [float(d["PROCESSED"] + d["QUARANTINED"] + d["FAILED"]) for d in q["days"]],
                "Files finished per day",
            ),
            _table(q["days"], ["day", "PROCESSED", "QUARANTINED", "FAILED"]),
        ),
    ]
    body = "".join(f"<h2>{escape(t)}</h2>{chart}{table}" for t, chart, table in sections)
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>s3-file-intake report — {escape(data['generated_at'][:10])}</title><style>{CSS}</style></head>"
        f'<body><main class="viz-root"><h1>Synthea claims analytics</h1>'
        f'<p class="sub">Stack {escape(data["stack"])} · generated {escape(data["generated_at"])} · '
        "synthetic data (Synthea), not real patients</p>"
        f'<div class="tiles">{tiles}</div>{body}'
        "<footer>Built by s3-file-intake: S3 → Lambda/Step Functions → silver (Glue) → "
        "dbt-athena gold (Parquet) → this page."
        "</footer></main></body></html>"
    )
