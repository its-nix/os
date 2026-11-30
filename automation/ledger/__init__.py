"""Session & outcome ledger: links sessions, cards, PRs, reviews, CI, deploys and outcomes.

Stdlib only. Each source has a pure parser (tested on fixtures) and a thin I/O layer. The ledger
database lives in a host state directory named by NIX_LEDGER_DB, never in the repository.
See automation/ledger/README.md for the report JSON contract.
"""
