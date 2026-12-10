"""``python -m controlvar_relay``: read the settings and serve.

A setting the relay cannot use stops it here: its sentence on standard error,
exit status 2. Otherwise one uvicorn worker serves on ``RELAY_LISTEN``, with:

* ``proxy_headers`` off, so the address the relay appends to
  ``X-Forwarded-For`` is the connection's own, never one a client wrote;
* the access log off: uvicorn's line holds the path with its query string
  (user ids, attributes), and the relay writes its own line instead;
* no ``Server`` or ``Date`` header of uvicorn's own, so a forwarded answer
  carries the server's;
* at most :data:`LIMIT_CONCURRENCY` connections and requests at once; uvicorn
  answers any more 503. Each request in flight holds at most its body (5 MiB,
  the server's limit) and the server's answer (``forward.MAX_ANSWER_BYTES``,
  8 MiB), twice for the moment its pieces are joined, so these buffers stay
  under about 2.6 GiB together.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Mapping, Optional

import uvicorn

from controlvar_relay.app import RelayApp, create_app
from controlvar_relay.settings import Settings, SettingsError
from controlvar_relay.store import NOTHING_KEPT

#: The most connections and requests uvicorn serves at once.
LIMIT_CONCURRENCY = 128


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
        limit_concurrency=LIMIT_CONCURRENCY,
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
    log = logging.getLogger("controlvar_relay")
    log.info(
        "The flag relay answers flag checks from the Controlvar server's ruleset"
        " and forwards the other SDK requests; listening on %s:%d.",
        settings.listen_host,
        settings.listen_port,
    )
    if settings.data_dir is None:
        log.info(NOTHING_KEPT)
    server = uvicorn.Server(server_config(create_app(settings), settings))
    server.run()
    return 0 if server.started else 1


if __name__ == "__main__":
    sys.exit(main())
