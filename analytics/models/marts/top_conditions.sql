-- Conditions ranked by the number of distinct patients ever diagnosed; active = no stop date.
with by_code as (
    select
        code,
        max(description) as description,
        count(distinct patient_id) as patients,
        count(distinct case when stopped_on is null then patient_id end) as active_patients
    from {{ ref('stg_conditions') }}
    group by code
)
select
    rank() over (order by patients desc, code) as condition_rank,
    code,
    description,
    patients,
    active_patients
from by_code
