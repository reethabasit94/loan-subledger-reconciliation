"""Daily loan subledger reconciliation: load extracts -> replay -> reconcile -> dbt -> alert.

* ``max_active_runs=1`` and ``depends_on_past``: business dates run in order, because each run
  resumes from the previous run's checkpoints and ages breaks from the previous day's.
* The run is idempotent per date: reruns rewrite that date's balances and breaks.
* Alerting is on the *unexplained* amount only; classified breaks route to their owners via the mart.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

from airflow import DAG
from airflow.exceptions import AirflowFailException
from airflow.operators.bash import BashOperator
from airflow.operators.python import PythonOperator

DB = os.environ.get("LOANRECON_DB", "/opt/loanrecon/data/loanrecon.duckdb")
LANDING = Path(os.environ.get("LOANRECON_LANDING", "/opt/loanrecon/data/landing"))
UNEXPLAINED_LIMIT = float(os.environ.get("LOANRECON_UNEXPLAINED_LIMIT", "500"))


def _load(ds: str, **_: object) -> dict:
    from datetime import date

    from loanrecon.store import connect, load_landing

    if not (LANDING / ds).exists():
        raise AirflowFailException(f"no extract delivered for {ds}")
    return load_landing(connect(DB), LANDING, date.fromisoformat(ds))


def _run(ds: str, **_: object) -> dict:
    from datetime import date

    from loanrecon.pipeline import run
    from loanrecon.store import connect

    return run(connect(DB), date.fromisoformat(ds))


def _alert(ds: str, **_: object) -> None:
    from datetime import date

    from loanrecon.pipeline import unexplained_amount
    from loanrecon.store import connect

    amount = unexplained_amount(connect(DB), date.fromisoformat(ds))
    if amount > UNEXPLAINED_LIMIT:
        raise AirflowFailException(f"{ds}: unexplained breaks total {amount} > {UNEXPLAINED_LIMIT}")


with DAG(
    dag_id="loan_recon_daily",
    start_date=datetime(2025, 3, 1),
    schedule="0 6 * * 1-5",
    catchup=True,
    max_active_runs=1,
    default_args={"depends_on_past": True, "retries": 2, "retry_delay": timedelta(minutes=10)},
    tags=["lending", "reconciliation"],
) as dag:
    load = PythonOperator(task_id="load_extracts", python_callable=_load)
    recon = PythonOperator(task_id="replay_and_reconcile", python_callable=_run)
    dbt = BashOperator(
        task_id="dbt_build",
        bash_command="cd /opt/loanrecon/dbt && dbt snapshot --profiles-dir . && dbt build --profiles-dir .",
        env={"LOANRECON_DB": DB},
        append_env=True,
    )
    alert = PythonOperator(task_id="alert_on_unexplained", python_callable=_alert)
    load >> recon >> dbt >> alert
