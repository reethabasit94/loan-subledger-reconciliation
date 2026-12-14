-- Engine subledger vs its own postings: summed loan balances equal the control-account balances.
-- Checked on the latest run date only: postings are rewritten when a backdated event replays a loan,
-- so earlier dates' expected balances are a record of what was known then, not of today's postings.
{{ config(severity='error') }}
with subledger as (
    select as_of, sum(principal) as principal, sum(interest) as interest, sum(fees) as fees
    from {{ ref('stg_expected_balances') }}
    where as_of = (select max(as_of) from {{ ref('stg_expected_balances') }})
    group by 1
),
gl as (
    select
        d.as_of,
        sum(case when p.account = '1200-loans-receivable' then p.amount else 0 end)    as principal,
        sum(case when p.account = '1210-interest-receivable' then p.amount else 0 end) as interest,
        sum(case when p.account = '1220-fees-receivable' then p.amount else 0 end)     as fees
    from subledger d
    join {{ source('servicing', 'postings') }} p on p.posted_on <= d.as_of
    group by 1
)
select s.*
from subledger s
join gl g using (as_of)
where s.principal <> g.principal or s.interest <> g.interest or s.fees <> g.fees
