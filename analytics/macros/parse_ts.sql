{# Synthea writes ISO-8601 timestamps ("2019-02-17T05:07:38Z") and plain dates ("2019-02-17").
   Returns a UTC timestamp without zone (from_iso8601_timestamp alone is "with time zone"). #}
{% macro parse_ts(col) -%}
coalesce(
    try(cast(from_iso8601_timestamp({{ col }}) as timestamp)),
    try(date_parse({{ col }}, '%Y-%m-%d'))
)
{%- endmacro %}

{% macro parse_num(col) -%}
try(cast(nullif({{ col }}, '') as double))
{%- endmacro %}

{# Keep one row per key, from the newest generator partition. #}
{% macro latest_by(key_cols) -%}
row_number() over (partition by {{ key_cols }} order by dt desc)
{%- endmacro %}

{# Silver keeps every generator run; gold reads only the newest one, as a snapshot.
   run_id is "<YYYYMMDD>-s<seed>", so max() is the latest reference date. Rows without run_id
   (written before runs were tagged) are ignored. #}
{% macro latest_run_filter(source_relation) -%}
run_id = (select max(run_id) from {{ source_relation }})
{%- endmacro %}
