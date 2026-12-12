with ranked as (
    select *, {{ latest_by('id') }} as rn
    from {{ source('silver', 'patients') }}
    where {{ latest_run_filter(source('silver', 'patients')) }}
      and id is not null and id <> ''
)
select
    id as patient_id,
    cast({{ parse_ts('birthdate') }} as date) as birth_date,
    cast({{ parse_ts('deathdate') }} as date) as death_date,
    gender,
    state,
    county,
    {{ parse_num('healthcare_expenses') }} as healthcare_expenses,
    {{ parse_num('healthcare_coverage') }} as healthcare_coverage,
    run_id,
    dt as loaded_dt
from ranked
where rn = 1
