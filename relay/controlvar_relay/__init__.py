"""The flag relay (#2212, beta): it answers an application's flag checks from
the Controlvar server's ruleset, also while the server is down, and forwards
its other SDK requests to the server.

It runs beside the applications, from source (``python -m controlvar_relay``).
It polls the server's ruleset and key list with its own key
(:mod:`controlvar_relay.polls`), keeps them in ``RELAY_DATA_DIR`` when that is
set (:mod:`controlvar_relay.store`), answers the flag checks it can be sure of
for a key in that list (:mod:`controlvar_relay.answers`), reports how many it
answered (:mod:`controlvar_relay.reports`), and passes every other request in
:mod:`controlvar_relay.paths` on to the server with the client's own key,
returning the server's answer. Health is at ``/health``.

It asks for the ruleset's second format (``?schema=2``) and reads whichever
the server sends: schema 1 with the Python SDK's evaluator, schema 2 with
:mod:`controlvar_relay.schema2`, which builds on that evaluator's public names.

It may import the standard library, starlette, uvicorn, httpx and the Python
SDK's evaluator (``controlvar.evaluator``, from sdk/python in this repository;
only the names in its ``__all__``), and nothing from ``backend`` or
``modules``. relay/tests/test_import_boundary.py checks that, and that
relay/requirements.txt pins exactly those three packages.
"""
