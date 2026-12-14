-- Month-end delinquency buckets and how loans moved between them (roll rates), from contract replay.
with month_end as (
    select loan_id, as_of, dpd, status
    from {{ ref('stg_expected_balances') }}
    where as_of = {{ dbt.last_day("as_of", "month") }}
),
bucketed as (
    select
        loan_id,
        as_of,
        case
            when status = 'charged_off' then 'charged_off'
            when status = 'paid_off' then 'paid_off'
            when dpd = 0 then 'current'
            when dpd < 30 then '1-29'
            when dpd < 60 then '30-59'
            when dpd < 90 then '60-89'
            else '90+'
        end as bucket
    from month_end
),
paired as (
    select
        cur.as_of,
        prev.bucket as from_bucket,
        cur.bucket  as to_bucket
    from bucketed cur
    join bucketed prev
        on prev.loan_id = cur.loan_id
       and prev.as_of = {{ dbt.last_day(dbt.dateadd("month", -1, "cur.as_of"), "month") }}
)
select
    as_of,
    from_bucket,
    to_bucket,
    count(*) as loans,
    count(*) * 1.0 / sum(count(*)) over (partition by as_of, from_bucket) as roll_rate
from paired
group by 1, 2, 3
