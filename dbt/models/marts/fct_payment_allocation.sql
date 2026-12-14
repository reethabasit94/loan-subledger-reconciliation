-- How each payment was split by the contract's waterfall (engine output), with the event's timing.
select
    a.loan_id,
    a.payment_id,
    a.effective_date,
    ev.recorded_at,
    ev.days_backdated,
    a.amount,
    a.fees,
    a.interest,
    a.principal,
    a.unapplied,
    a.recovery
from {{ source('servicing', 'allocations') }} a
left join {{ ref('stg_events') }} ev
    on ev.loan_id = a.loan_id and ev.event_id = a.payment_id
