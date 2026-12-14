{% snapshot loan_terms_snapshot %}
{{
    config(
        target_schema='snapshots',
        unique_key='loan_id',
        strategy='check',
        check_cols=['annual_rate', 'term_months', 'day_count', 'waterfall', 'rounding', 'margin', 'rate_floor', 'rate_cap'],
        invalidate_hard_deletes=True
    )
}}
-- SCD2 of contract terms: a servicing-platform configuration change (day count, waterfall) shows up
-- here with the date it happened, which is usually the first day of a new break cause.
select * from {{ ref('stg_loan_terms') }}
{% endsnapshot %}
