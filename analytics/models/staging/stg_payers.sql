with ranked as (
    select *, {{ latest_by('id') }} as rn
    from {{ source('silver', 'payers') }}
    where id is not null and id <> ''
)
select
    id as payer_id,
    name as payer_name,
    ownership,
    dt as loaded_dt
from ranked
where rn = 1
