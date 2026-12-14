"""loanrecon CLI: simulate | load | run | serve."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="loanrecon")
    p.add_argument("--db", default="data/loanrecon.duckdb")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("simulate", help="write sample daily extracts to data/landing")
    s.add_argument("--loans", type=int, default=200)
    s.add_argument("--first", type=date.fromisoformat, default=date(2025, 3, 1))
    s.add_argument("--last", type=date.fromisoformat, default=date(2025, 3, 31))
    ld = sub.add_parser("load", help="merge landing extracts (idempotent)")
    ld.add_argument("--landing", type=Path, default=Path("data/landing"))
    ld.add_argument("--through", type=date.fromisoformat)
    r = sub.add_parser("run", help="replay + reconcile for one business date")
    r.add_argument("as_of", type=date.fromisoformat)
    sv = sub.add_parser("serve")
    sv.add_argument("--port", type=int, default=8650)
    a = p.parse_args(argv)

    if a.cmd == "simulate":
        from .simulate import portfolio, write_extracts

        days = write_extracts(portfolio(a.loans), Path("data/landing"), a.first, a.last)
        print(json.dumps({"days": len(days), "landing": "data/landing"}))
    elif a.cmd == "load":
        from .store import connect, load_landing

        print(json.dumps(load_landing(connect(a.db), a.landing, a.through)))
    elif a.cmd == "run":
        from .pipeline import run
        from .store import connect

        print(json.dumps(run(connect(a.db), a.as_of), default=str))
    else:
        import uvicorn

        uvicorn.run("loanrecon.api:app", host="0.0.0.0", port=a.port)


if __name__ == "__main__":
    main()
