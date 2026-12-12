select
    cast(date_trunc('month', started_at) as date) as month_start,
    encounter_class,
    count(*) as encounters,
    count(distinct patient_id) as patients,
    round(avg(total_claim_cost), 2) as avg_claim_cost
from {{ ref('stg_encounters') }}
where started_at is not null
group by 1, 2
