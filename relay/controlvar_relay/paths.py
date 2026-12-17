"""The SDK paths the flag relay answers or forwards, and the one it refuses.

Plain data with no imports: backend/tests/smoke/test_relay_path_inventory.py
and the docs test read it with ``ast``. A request whose method and path match
no row is answered 404, a listed path with another method included.

``ANSWER``: the relay answers the flag check from the server's ruleset when it
can be sure of the server's answer (controlvar_relay/answers.py), and forwards
it otherwise, exactly as a ``FORWARD`` row.

``{name}`` is one path segment: the flag key or the user id. Every other
segment matches only itself, byte for byte.
"""

FORWARD = "forward"
ANSWER = "answer"
REFUSE = "refuse"

#: ``(method, path template, what the relay does)``.
PATHS = (
    ("POST", "/api/v1/tracking/assign", FORWARD),
    ("POST", "/api/v1/tracking/assign/batch", FORWARD),
    ("POST", "/api/v1/tracking/track", FORWARD),
    ("POST", "/api/v1/tracking/events", FORWARD),
    ("POST", "/api/v1/tracking/batch", FORWARD),
    ("POST", "/api/v1/tracking/alias", FORWARD),
    ("POST", "/api/v1/tracking/errors", FORWARD),
    ("POST", "/api/v1/tracking/errors/batch", FORWARD),
    ("POST", "/api/v1/tracking/evaluations", FORWARD),
    ("POST", "/api/v1/tracking/visual", FORWARD),
    ("POST", "/api/v1/tracking/visual/preview", FORWARD),
    ("GET", "/api/v1/tracking/assignments/{user_id}", FORWARD),
    ("GET", "/api/v1/feature-flags/evaluate/{flag_key}", ANSWER),
    ("POST", "/api/v1/feature-flags/evaluate/{flag_key}", ANSWER),
    ("GET", "/api/v1/feature-flags/user/{user_id}", ANSWER),
    ("GET", "/api/v1/sdk/ruleset", FORWARD),
    # The visual editor's one-time sign-in, from an editor link. The relay
    # takes no part in it: a page opened with that link must send it to the
    # server, so its script's data-api-url names the server, not the relay.
    ("POST", "/api/v1/visual-editor/tickets/claim", REFUSE),
)

#: ``(method, path template, names)``: names a row's ``{name}`` segment may
#: not take, compared after percent-decoding. The server's router takes such a
#: path as another of its routes, one of the same shape registered first, so
#: the relay answers it 404. Server 0.52.0 and later needs no entry. A new
#: overlap is fixed in the server's route order, not here: an entry is only for
#: a server that is already released.
#: backend/tests/smoke/test_relay_path_inventory.py finds these, and fails when
#: one is missing or no longer needed.
NOT_NAMES = ()
