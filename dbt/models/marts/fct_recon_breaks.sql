select
    b.loan_id,
    b.as_of,
    b.component,
    b.expected,
    b.reported,
    b.diff,
    b.cause,
    split_part(b.cause, ':', 1)                                as cause_family,
    b.first_seen,
    {{ dbt.datediff("b.first_seen", "b.as_of", "day") }}       as age_days,
    l.product,
    l.day_count                                                 as contract_day_count
from {{ source('servicing', 'recon_breaks') }} b
left join {{ ref('dim_loan') }} l using (loan_id)
