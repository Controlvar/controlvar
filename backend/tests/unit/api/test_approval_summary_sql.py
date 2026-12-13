"""The change summary's statement joins in nothing but fixed text and its table.

``_summary_sql()`` carries ``# nosec B608``, which covers the whole joined
expression: anything added to it later would be silenced too. This pins the
premise the exemption rests on: the function takes no argument, and the one
name it joins in that is not ``SUMMARISED``'s fixed text is the table, whose
schema is ``POSTGRES_SCHEMA`` and is therefore quoted through the dialect.
"""

from __future__ import annotations

import inspect

import pytest

from backend.app.api import flag_approval_gate
from backend.app.models.flag_approval import FlagApprovalRequest


def test_the_summary_statement_takes_no_argument():
    assert not inspect.signature(flag_approval_gate._summary_sql).parameters


@pytest.mark.regression
def test_the_summary_statement_quotes_its_schema(monkeypatch):
    monkeypatch.setattr(FlagApprovalRequest.__table__, "schema", "Exp-Stage")
    sql = flag_approval_gate._summary_sql()
    assert ' FROM "Exp-Stage".flag_approval_requests WHERE id IN :ids ' in sql
