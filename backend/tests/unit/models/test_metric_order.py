"""An experiment's metrics load by name in code-point order, then id (#2383).

Without an ORDER BY PostgreSQL returns the rows in their physical order, so
"the first metric" could change after an unrelated update. The order is
``name COLLATE "C"``: by code point, uppercase before lowercase, as Python
sorts the names for ``GET /results``. The database's own collation could put
``alpha`` before ``Zeta``, and on some PostgreSQL images (musl) it may behave
like "C" anyway, so a database test could pass without the collation. This
reads the SQL instead, with no database.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import joinedload

from backend.app.models.experiment import Experiment

pytestmark = [pytest.mark.unit, pytest.mark.regression]


def test_the_metrics_load_by_name_in_code_point_order_then_id():
    query = select(Experiment).options(joinedload(Experiment.metric_definitions))
    sql = str(query.compile(dialect=postgresql.dialect()))
    assert 'ORDER BY metrics_1.name COLLATE "C", metrics_1.id' in sql, sql
