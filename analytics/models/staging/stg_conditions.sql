with ranked as (
    select *, {{ latest_by("patient, encounter, code, start") }} as rn
    from {{ source('silver', 'conditions') }}
    where {{ latest_run_filter(source('silver', 'conditions')) }}
      and patient is not null and code is not null
)
select
    {{ dbt.concat(["patient", "'|'", "coalesce(encounter, '')", "'|'", "code", "'|'", "coalesce(start, '')"]) }} as condition_key,
    patient as patient_id,
    encounter as encounter_id,
    code,
    description,
    cast({{ parse_ts('start') }} as date) as started_on,
    cast({{ parse_ts('stop') }} as date) as stopped_on,
    run_id,
    dt as loaded_dt
from ranked
where rn = 1
