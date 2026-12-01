"""``python -m controlvar_relay``: read the settings and serve.

A setting the relay cannot use stops it here: its sentence on standard error,
exit status 2. Otherwise one uvicorn worker serves on ``RELAY_LISTEN``, with:

* ``proxy_headers`` off, so the address the relay appends to
  ``X-Forwarded-For`` is the connection's own, never one a client wrote;
* the access log off: uvicorn's line holds the path with its query string
  (user ids, attributes), and the relay writes its own line instead;
* no ``Server`` or ``Date`` header of uvicorn's own, so a forwarded answer
  carries the server's.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Mapping, Optional

import uvicorn

from controlvar_relay.app import RelayApp, create_app
from controlvar_relay.settings import Settings, SettingsError


def server_config(app: RelayApp, settings: Settings) -> uvicorn.Config:
    return uvicorn.Config(
        app,
        host=settings.listen_host,
        port=settings.listen_port,
        workers=1,
        proxy_headers=False,
        access_log=False,
        server_header=False,
        date_header=False,
        lifespan="on",
        ws="none",
        log_config=None,
    )


def main(environ: Optional[Mapping[str, str]] = None) -> int:
    try:
        settings = Settings.from_environ(os.environ if environ is None else environ)
    except SettingsError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("controlvar_relay").info(
        "The flag relay forwards SDK requests to the Controlvar server;"
        " listening on %s:%d.",
        settings.listen_host,
        settings.listen_port,
    )
    server = uvicorn.Server(server_config(create_app(settings), settings))
    server.run()
    return 0 if server.started else 1


if __name__ == "__main__":
    sys.exit(main())
