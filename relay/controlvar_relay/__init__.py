"""The flag relay (#2212, beta): it forwards an application's SDK requests to
the Controlvar server.

It runs beside the applications, from source (``python -m controlvar_relay``),
and passes the SDK paths in :mod:`controlvar_relay.paths` on to the server
with the client's own key, returning the server's answer. It answers nothing
from its own copy of the flags yet: every flag check is the server's answer,
and while the server cannot be reached a forwarded request gets 502 or 504.

It may import the standard library, starlette, uvicorn, httpx and the Python
SDK's evaluator (``controlvar.evaluator``, from sdk/python in this repository),
and nothing from ``backend`` or ``modules``. relay/tests/test_import_boundary.py
checks that, and that relay/requirements.txt pins exactly those three packages.
"""
