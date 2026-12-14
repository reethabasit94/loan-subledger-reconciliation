-- Engine postings rolled up by account and day: the subledger's own trial balance.
select
    posted_on,
    account,
    sum(amount)                                                       as net_amount,
    sum(sum(amount)) over (partition by account order by posted_on)   as running_balance
from {{ source('servicing', 'postings') }}
group by 1, 2
