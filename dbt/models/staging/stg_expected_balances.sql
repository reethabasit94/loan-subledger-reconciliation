select loan_id, as_of, principal, interest, fees, suspense, dpd, status
from {{ source('servicing', 'expected_balances') }}
