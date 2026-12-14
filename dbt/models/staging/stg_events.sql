select
    loan_id,
    event_id,
    kind,
    effective_date,
    recorded_at,
    {{ dbt.datediff("effective_date", "recorded_at", "day") }} as days_backdated,
    cast(amount as decimal(18, 2)) as amount,
    ref                              as reversed_payment_id,
    data,
    extract_date
from {{ source('servicing', 'events') }}
