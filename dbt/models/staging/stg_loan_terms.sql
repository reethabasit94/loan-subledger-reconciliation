select
    loan_id,
    product,
    cast(principal as decimal(18, 2))   as original_principal,
    cast(annual_rate as decimal(9, 6))  as annual_rate,
    term_months,
    origination_date,
    first_payment_date,
    day_count,
    waterfall,
    rounding,
    margin,
    rate_floor,
    rate_cap,
    margin is not null                  as is_variable_rate,
    extract_date
from {{ source('servicing', 'loan_terms') }}
