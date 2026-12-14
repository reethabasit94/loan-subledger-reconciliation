-- Current terms per loan; history lives in the loan_terms_snapshot (SCD2).
select
    loan_id,
    product,
    original_principal,
    annual_rate,
    term_months,
    origination_date,
    first_payment_date,
    day_count,
    waterfall,
    rounding,
    is_variable_rate,
    dbt_valid_from as terms_valid_from
from {{ ref('loan_terms_snapshot') }}
where dbt_valid_to is null
