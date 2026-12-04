"""backend/tests/integration/relay: the flag relay in front of the real API.

The relay lives in relay/ (its package is ``controlvar_relay``) and is not
installed in the backend's environment, so this puts relay/ on ``sys.path``.
Nothing else: the relay imports only starlette, uvicorn and httpx, which the
backend's requirements already pin at the relay's versions.
"""

from __future__ import annotations

import sys
from pathlib import Path

RELAY = Path(__file__).resolve().parents[4] / "relay"
if str(RELAY) not in sys.path:
    sys.path.insert(0, str(RELAY))
