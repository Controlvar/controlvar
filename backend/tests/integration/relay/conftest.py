"""backend/tests/integration/relay: the flag relay in front of the real API.

The relay lives in relay/ (its package is ``controlvar_relay``) and is not
installed in the backend's environment, and neither is the Python SDK whose
evaluator it uses (sdk/python, package ``controlvar``). This puts both on
``sys.path``, ahead of anything installed, so the relay and the evaluator are
this tree's (test_relay_answers_from_the_ruleset.py checks where the evaluator
was loaded from). Nothing else: the relay imports only starlette, uvicorn and
httpx besides, which the backend's requirements already pin at the relay's
versions.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
for path in (REPO / "relay", REPO / "sdk" / "python"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
