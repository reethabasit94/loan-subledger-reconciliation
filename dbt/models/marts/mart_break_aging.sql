-- The recon team's daily view: open breaks by cause and age bucket.
select
    as_of,
    cause_family,
    case
        when age_days <= 1 then '0-1d'
        when age_days <= 5 then '2-5d'
        when age_days <= 30 then '6-30d'
        else '30d+'
    end                                as age_bucket,
    count(distinct loan_id)            as loans,
    sum(abs(diff))                     as abs_amount
from {{ ref('fct_recon_breaks') }}
group by 1, 2, 3
