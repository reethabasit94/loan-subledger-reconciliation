-- Double entry: every event's postings net to zero.
select loan_id, event_id, sum(amount) as net
from {{ source('servicing', 'postings') }}
group by 1, 2
having sum(amount) <> 0
