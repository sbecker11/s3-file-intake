with ranked as (
    select *, {{ latest_by('id') }} as rn
    from {{ source('silver', 'encounters') }}
    where {{ latest_run_filter(source('silver', 'encounters')) }}
      and id is not null and id <> ''
)
select
    id as encounter_id,
    patient as patient_id,
    payer as payer_id,
    {{ parse_ts('start') }} as started_at,
    {{ parse_ts('stop') }} as stopped_at,
    lower(encounterclass) as encounter_class,
    code,
    description,
    {{ parse_num('base_encounter_cost') }} as base_cost,
    {{ parse_num('total_claim_cost') }} as total_claim_cost,
    {{ parse_num('payer_coverage') }} as payer_coverage,
    run_id,
    dt as loaded_dt
from ranked
where rn = 1
