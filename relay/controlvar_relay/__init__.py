"""The flag relay (#2212), not built yet.

The relay is meant to run beside an application, answer its flag checks from a
copy of the server's ruleset, and pass its other SDK requests on to the server.
Nothing here runs yet: this package fixes where the relay lives and what it may
import.

It may import the standard library, starlette, uvicorn, httpx and the Python
SDK's evaluator (``controlvar.evaluator``, from sdk/python in this repository),
and nothing from ``backend`` or ``modules``. relay/tests/test_import_boundary.py
checks that, and that relay/requirements.txt pins exactly those three packages.
"""
