-- One row per loan and business date: what the contract implies next to what the servicer reports.
select
    coalesce(e.loan_id, s.loan_id)              as loan_id,
    coalesce(e.as_of, s.as_of)                  as as_of,
    e.status,
    e.dpd,
    e.principal                                 as expected_principal,
    s.principal                                 as reported_principal,
    e.interest                                  as expected_interest,
    s.interest                                  as reported_interest,
    e.fees                                      as expected_fees,
    s.fees                                      as reported_fees,
    coalesce(s.principal, 0) - coalesce(e.principal, 0) as principal_diff,
    coalesce(s.interest, 0)  - coalesce(e.interest, 0)  as interest_diff,
    coalesce(s.fees, 0)      - coalesce(e.fees, 0)      as fees_diff,
    e.loan_id is null                           as missing_in_contracts,
    s.loan_id is null                           as missing_in_servicer
from {{ ref('stg_expected_balances') }} e
full outer join {{ ref('stg_servicer_balances') }} s
    on e.loan_id = s.loan_id and e.as_of = s.as_of
