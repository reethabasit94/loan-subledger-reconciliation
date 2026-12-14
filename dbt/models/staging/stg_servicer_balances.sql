select loan_id, as_of, principal, interest, fees, extract_date
from {{ source('servicing', 'servicer_balances') }}
