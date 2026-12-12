"""Write the Glue silver tables into template.yaml from schemas/silver_tables.json.

    python scripts/gen_glue_tables.py           # rewrite the generated block in template.yaml
    python scripts/gen_glue_tables.py --check   # exit 1 if the block is out of date

Every column is a string (casts happen in dbt staging). Partitions use projection on dt, so no
crawlers and no MSCK REPAIR are needed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schemas" / "silver_tables.json"
TEMPLATE = ROOT / "template.yaml"
BEGIN = "  # BEGIN GENERATED GLUE TABLES (scripts/gen_glue_tables.py; edit schemas/silver_tables.json)\n"
END = "  # END GENERATED GLUE TABLES\n"


def logical_id(table: str) -> str:
    return "Silver" + "".join(p.capitalize() for p in table.split("_")) + "Table"


def render(tables: dict[str, list[str]]) -> str:
    out = [BEGIN]
    for table, columns in sorted(tables.items()):
        out.append(f"""  {logical_id(table)}:
    Type: AWS::Glue::Table
    Properties:
      CatalogId: !Ref AWS::AccountId
      DatabaseName: !Ref GlueDatabase
      TableInput:
        Name: {table}
        TableType: EXTERNAL_TABLE
        Parameters:
          classification: json
          projection.enabled: "true"
          projection.dt.type: date
          projection.dt.format: yyyy-MM-dd
          projection.dt.range: "2026-01-01,NOW"
          projection.dt.interval: "1"
          projection.dt.interval.unit: DAYS
          storage.location.template: !Sub "s3://${{IntakeBucket}}/silver/{table}/dt=${{!dt}}/"
        PartitionKeys:
          - Name: dt
            Type: string
        StorageDescriptor:
          Location: !Sub "s3://${{IntakeBucket}}/silver/{table}/"
          InputFormat: org.apache.hadoop.mapred.TextInputFormat
          OutputFormat: org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat
          SerdeInfo:
            SerializationLibrary: org.openx.data.jsonserde.JsonSerDe
            Parameters:
              case.insensitive: "true"
          Columns:
""")
        out += [f"            - {{Name: {c}, Type: string}}\n" for c in columns]
        out.append("\n")
    out.append(END)
    return "".join(out)


def main(argv: list[str]) -> int:
    tables = json.loads(SCHEMA.read_text())["tables"]
    text = TEMPLATE.read_text()
    start, end = text.index(BEGIN), text.index(END) + len(END)
    new = text[:start] + render(tables) + text[end:]
    if "--check" in argv:
        if new != text:
            print("template.yaml is out of date: run python scripts/gen_glue_tables.py", file=sys.stderr)
            return 1
        return 0
    TEMPLATE.write_text(new)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
