-- Encounter claim cost and payer coverage by payer and month (Synthea records costs on encounters).
select
    cast(date_trunc('month', e.started_at) as date) as month_start,
    e.payer_id,
    coalesce(p.payer_name, 'Unknown') as payer_name,
    count(*) as encounters,
    count(distinct e.patient_id) as patients,
    round(sum(e.total_claim_cost), 2) as total_claim_cost,
    round(sum(e.payer_coverage), 2) as payer_coverage,
    round(sum(e.total_claim_cost) - sum(e.payer_coverage), 2) as patient_responsibility
from {{ ref('stg_encounters') }} e
left join {{ ref('stg_payers') }} p on p.payer_id = e.payer_id
where e.started_at is not null
group by 1, 2, 3
