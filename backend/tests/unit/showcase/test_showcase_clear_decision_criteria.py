"""A made experiment's decision criteria, cleared off camera (#2667).

Guided setup saves default decision criteria with every experiment it makes
(#2656: a minimum run time of 7 days), so an experiment started minutes before
is not called a winner. A video that films its winner minutes after Start
clears them off camera, between the create beat and the start, and says so on
screen. This file holds the tool's half, on a storyboard of its own (no
video's):

* the step ``clear_decision_criteria`` and its row in ``OFF_CAMERA_KINDS``
  (off-camera setup, so its scene must state it), the union and the table
  naming the same steps;
* where it may stand, refused at load: once, for the made experiment only, on
  the scene that opens that experiment's own page, right after the create
  beat whose exit is exactly the click on Create and the wait for Start, and
  with no click on Start before it;
* the opener ``experiment_of``: the experiment's own page, by its name, on
  the dashboard only;
* the run's ``clear_decision_criteria``: the id through ``run.experiment_id``,
  a GET that must find a draft holding criteria, a PUT of exactly
  ``{"decision_criteria": null}``, both through ``offcamera.send`` (its
  default sender), and an answer with the key present and null, or refused;
* ``before_scene`` running it ahead of the incident's fallback, with or
  without an incident, and ``record`` handing it the real one.

Each property is shown holding, then refused on a planted defect. No browser,
Docker, network or database: stand-in openers, senders and pages.
"""

from __future__ import annotations

import copy
import functools
import json
import typing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Tuple

import pytest
from showcase.capture import config, director, guard, offcamera, run, storyboard
from showcase.capture.stack import StackError

pytestmark = [pytest.mark.unit]

SHOWCASE = Path(__file__).resolve().parents[4] / "tests" / "acceptance" / "showcase"
SOURCE = "99-made-and-started.yaml"
API = "http://127.0.0.1:28400"
DASH = "http://127.0.0.1:28401"
NAME = "Checkout flow test"
OTHER_NAME = "Checkout Button Color"
EXPERIMENT = "5f0c2a9e-0000-4000-8000-00000000c1ea"
OTHER = "5f0c2a9e-0000-4000-8000-00000000c1eb"
#: A stand-in for the run's admin token.
TOKEN = "stand-in-token-" + "t" * 24
PATH = f"/api/v1/experiments/{EXPERIMENT}"
#: What guided setup saves with every experiment it makes (#2656).
CRITERIA = {"target_effect": None, "min_runtime_days": 7}
#: The draft as GET /api/v1/experiments/{id} answers it, and the PUT's answer.
DRAFT = {
    "id": EXPERIMENT,
    "name": NAME,
    "status": "draft",
    "decision_criteria": CRITERIA,
}
CLEARED = {"id": EXPERIMENT, "name": NAME, "status": "draft", "decision_criteria": None}
#: The create beat's exit, as a storyboard writes it.
CREATE_EXIT = [
    {"click": {"testid": "wizard-create"}},
    {"wait_for": {"testid": "action-start"}},
]
STATED = "Decision criteria cleared off camera"


def synthetic() -> Dict[str, Any]:
    """A storyboard of this file's own: it makes the experiment in guided
    setup (one beat stands for the wizard), clears its criteria off camera,
    starts it, runs the traffic and reads the result."""
    return {
        "slug": "99-made-and-started",
        "title": "Made and started",
        "seed": "demo",
        "seed_counts": {"experiments": 3, "feature_flags": 2, "users": 4},
        "traffic": {
            "experiment": NAME,
            "users": 1000,
            "seed": 7,
            "control_rate": 0.05,
            "treatment_rate": 0.06,
            "event": "purchase",
        },
        "end_state": {
            "signed_in_as": "admin@demo.com",
            "experiment": {
                "name": NAME,
                "key": "checkout_flow_test",
                "status": "active",
                "winner": "Treatment",
                "shown": "recommendation",
                "mde": 0.1,
                "planned": "planned",
                "effect": "effect",
            },
        },
        "scenes": [
            {
                "id": "setup",
                "open": "/experiments/new",
                "signed_in": True,
                "departures": [
                    {"kind": "off-camera setup", "says": "Signed in off camera"}
                ],
                "beats": [
                    {
                        "cue": "Signed in off camera. Review it, then create it.",
                        "focus": {"testid": "wizard-review"},
                        "exit": copy.deepcopy(CREATE_EXIT),
                    }
                ],
            },
            {
                "id": "start",
                "experiment_of": NAME,
                "off_camera": [{"clear_decision_criteria": NAME}],
                "departures": [{"kind": "off-camera setup", "says": STATED}],
                "beats": [
                    {
                        "cue": f"{STATED}. Start it.",
                        "focus": {"testid": "experiment-status"},
                        "steps": [{"click": {"testid": "action-start"}}],
                    }
                ],
            },
            {
                "id": "later",
                "traffic": "run",
                "departures": [
                    {"kind": "simulated traffic", "says": "simulated in minutes"},
                    {"kind": "time skip", "says": "the results page reads Duration"},
                ],
                "card": {
                    "label": "Off camera",
                    "headline": "Shoppers later",
                    "note": "Sent by the tool, so the results page reads Duration 0d.",
                },
                "beats": [
                    {
                        "cue": "Two weeks of shoppers, simulated in minutes.",
                        "focus": {"css": "#headline"},
                    }
                ],
            },
            {
                "id": "result",
                "results_of": NAME,
                "warm_results": [NAME],
                "departures": [
                    {"kind": "off-camera setup", "says": "Computed off camera first"}
                ],
                "beats": [
                    {
                        "cue": "Computed off camera first: Treatment wins.",
                        "focus": {"testid": "experiment-summary"},
                        "record": {
                            "recommendation": {"testid": "recommendation-reason"},
                            "planned": {"testid": "planned-sample"},
                            "effect": {"testid": "planned-sample-effect"},
                        },
                    }
                ],
            },
        ],
    }


def board(data: Dict[str, Any] | None = None) -> storyboard.Storyboard:
    return storyboard.parse(synthetic() if data is None else data, source=SOURCE)


def scene_of(data: Dict[str, Any], scene_id: str) -> Dict[str, Any]:
    return next(s for s in data["scenes"] if s["id"] == scene_id)


def refused(data: Dict[str, Any]) -> str:
    with pytest.raises(storyboard.StoryboardError) as raised:
        storyboard.parse(data, source=SOURCE)
    return str(raised.value)


# ---------------------------------------------------------------------------
# The step and its row: off-camera setup, the union and the table the same
# ---------------------------------------------------------------------------


def test_the_step_loads_by_the_experiments_name():
    (item,) = board().scenes[1].off_camera
    assert isinstance(item, storyboard.ClearDecisionCriteria)
    assert item.clear_decision_criteria == NAME
    for wrong in (
        {"clear_decision_criteria": ""},
        {"clear_decision_criteria": NAME, "experiment": NAME},
    ):
        data = synthetic()
        scene_of(data, "start")["off_camera"] = [wrong]
        assert "off_camera" in refused(data), wrong


def test_the_off_camera_list_and_its_table_name_the_same_steps():
    """The table is read only by ``required_departures``, at the run's
    preflight: a step in the union without a row would load, then stop the
    run there with a KeyError. So the union and the table are held equal here,
    beside the hand-typed set in test_showcase_streampulse_rollout.py."""
    assert set(typing.get_args(storyboard.OffCamera)) == set(
        storyboard.OFF_CAMERA_KINDS
    )
    assert (
        storyboard.OFF_CAMERA_KINDS[storyboard.ClearDecisionCriteria]
        == "off-camera setup"
    )
    assert storyboard.ClearDecisionCriteria not in storyboard.INCIDENT_KINDS


def test_the_scene_that_clears_the_criteria_states_it_on_screen():
    made = board()
    assert storyboard.required_departures(made) == [
        ("setup", "off-camera setup"),
        ("start", "off-camera setup"),
        ("later", "simulated traffic"),
        ("later", "time skip"),
        ("result", "off-camera setup"),
    ]
    assert storyboard.departure_problems(made) == []
    data = synthetic()
    scene_of(data, "start")["departures"] = []
    assert storyboard.departure_problems(board(data)) == [
        "scene start: off-camera setup is not stated on screen (departures)"
    ]


# ---------------------------------------------------------------------------
# Where it stands, refused at load
# ---------------------------------------------------------------------------


def _twice(data):
    scene_of(data, "result")["off_camera"] = [{"clear_decision_criteria": NAME}]


def _another_experiment(data):
    start = scene_of(data, "start")
    start["off_camera"] = [{"clear_decision_criteria": OTHER_NAME}]
    start["experiment_of"] = OTHER_NAME


def _no_experiment_end_state(data):
    data["end_state"] = {"signed_in_as": "admin@demo.com", "experiments_listed": 3}


def _opens_the_list(data):
    start = scene_of(data, "start")
    start.pop("experiment_of")
    start["open"] = "/experiments"


def _opens_another_experiment(data):
    scene_of(data, "start")["experiment_of"] = OTHER_NAME


def _create_exit(data, steps):
    scene_of(data, "setup")["beats"][-1]["exit"] = steps


def _create_beat_not_last(data):
    scene_of(data, "setup")["beats"].append(
        {"cue": "It is made.", "focus": {"testid": "experiment-status"}}
    )


def _first_scene(data):
    data["scenes"] = data["scenes"][1:]


def _start_clicked_in_setup(data):
    scene_of(data, "setup")["beats"][-1]["steps"] = [
        {"click": {"testid": "action-start"}}
    ]


def _start_clicked_in_a_cut(data):
    scene_of(data, "setup")["beats"].insert(
        0,
        {
            "before": [{"click": {"testid": "action-start"}}],
            "cue": "Name it.",
            "focus": {"testid": "experiment-name"},
        },
    )


#: Why the step is out of place, when the create beat's exit is not exactly
#: the click on Create and the wait for Start.
NOT_AFTER_CREATE = (
    "scene start clears the decision criteria between create and start: the"
    " scene before it ends on the create beat, whose exit is exactly a click on"
    " wizard-create and a wait_for action-start"
)
CLICKED_START = (
    "scene setup clicks action-start before scene start clears the decision"
    " criteria: a started experiment's criteria cannot be cleared"
)
NOT_ITS_PAGE = (
    f"scene start clears the decision criteria of {NAME!r} off camera, so it"
    f" opens that experiment's page (experiment_of: {NAME!r}), loaded after the"
    " change"
)


@pytest.mark.parametrize(
    "change, words",
    [
        pytest.param(
            _twice,
            "clear_decision_criteria runs 2 times: once, between the create beat"
            " and the start",
            id="twice",
        ),
        pytest.param(
            _another_experiment,
            f"scene start clears the decision criteria of {OTHER_NAME!r}: only the"
            f" experiment the video makes (end_state.experiment: {NAME!r})",
            id="not-the-made-experiment",
        ),
        pytest.param(
            _no_experiment_end_state,
            f"scene start clears the decision criteria of {NAME!r}: only the"
            " experiment the video makes (end_state.experiment: None)",
            id="no-experiment-end-state",
        ),
        pytest.param(_opens_the_list, NOT_ITS_PAGE, id="opens-the-list"),
        pytest.param(_opens_another_experiment, NOT_ITS_PAGE, id="opens-another"),
        pytest.param(
            lambda data: _create_exit(data, CREATE_EXIT[:1]),
            NOT_AFTER_CREATE,
            id="exit-without-the-wait",
        ),
        pytest.param(
            lambda data: _create_exit(
                data,
                [CREATE_EXIT[0], {"wait_for": {"testid": "experiment-status"}}],
            ),
            NOT_AFTER_CREATE,
            id="exit-waits-for-another",
        ),
        pytest.param(
            lambda data: _create_exit(
                data, [*CREATE_EXIT, {"move": {"testid": "experiment-status"}}]
            ),
            NOT_AFTER_CREATE,
            id="exit-with-more",
        ),
        pytest.param(
            lambda data: _create_exit(
                data, [{"click": {"testid": "wizard-next"}}, CREATE_EXIT[1]]
            ),
            NOT_AFTER_CREATE,
            id="exit-clicks-another",
        ),
        pytest.param(_create_beat_not_last, NOT_AFTER_CREATE, id="create-not-last"),
        pytest.param(_first_scene, NOT_AFTER_CREATE, id="first-scene"),
        pytest.param(_start_clicked_in_setup, CLICKED_START, id="start-in-setup"),
        pytest.param(_start_clicked_in_a_cut, CLICKED_START, id="start-in-a-cut"),
    ],
)
def test_where_the_step_stands_is_refused_at_load(change, words):
    data = synthetic()
    change(data)
    assert words in refused(data)


def test_without_the_step_none_of_its_rules_applies():
    """The rules hold only where the step is: a storyboard without it whose
    first scene both creates and starts loads, and so does every video's."""
    data = synthetic()
    start = scene_of(data, "start")
    start["off_camera"] = []
    start["departures"] = []
    start["beats"][0]["cue"] = "Start it, and it is ready for shoppers."
    setup = scene_of(data, "setup")["beats"][-1]
    setup["exit"] = CREATE_EXIT[:1]
    setup["steps"] = [{"click": {"testid": "action-start"}}]
    assert board(data).scenes[1].off_camera == []
    for slug, relative in config.VIDEOS.items():
        assert storyboard.load(SHOWCASE / relative).slug == slug


# ---------------------------------------------------------------------------
# The opener: an experiment's own page, by its name, on the dashboard only
# ---------------------------------------------------------------------------


def a_scene(**fields: Any) -> storyboard.Scene:
    data: Dict[str, Any] = {
        "id": "start",
        "beats": [{"cue": "Start it.", "focus": {"testid": "experiment-status"}}],
    }
    data.update(fields)
    return storyboard.Scene.model_validate(data, strict=False)


def test_an_experiments_page_is_one_opener_and_the_dashboards_only():
    assert a_scene(experiment_of=NAME).experiment_of == NAME
    for other in ({"open": "/experiments"}, {"results_of": NAME}):
        with pytest.raises(ValueError, match="exactly one, not both"):
            a_scene(experiment_of=NAME, **other)
    with pytest.raises(ValueError, match="a shoplab scene opens a page of the app"):
        a_scene(experiment_of=NAME, app="shoplab")
    with pytest.raises(ValueError, match="experiment_of"):
        a_scene(experiment_of="")


class Clock:
    ms = 0.0


@pytest.fixture(autouse=True)
def _stand_in_clock(monkeypatch):
    """The director's clock advances only when a page waits (no real sleeping)."""
    Clock.ms = 0.0
    monkeypatch.setattr(director, "_now_ms", lambda: Clock.ms)


class Page:
    """Stands in for a Playwright page: what it was sent to, nothing drawn."""

    def __init__(self):
        self.handlers: Dict[str, List[Callable[[Any], None]]] = {}
        self.visits: List[str] = []

    def goto(self, url):
        self.visits.append(url)

    def wait_for_timeout(self, ms):
        Clock.ms += ms

    def wait_for_load_state(self, *args, **kwargs):
        pass

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)


class Context(Page):
    def route(self, *args):
        pass

    def route_web_socket(self, *args):
        pass

    def add_init_script(self, script):
        pass


def a_director(tmp_path: Path, resolve: Any) -> Tuple[Any, Page]:
    """A director whose scene() runs for real; only the drawing, the needle
    reads and the beats are stood in for."""
    page, context = Page(), Context()
    made = director.Director(
        context=context,
        page=page,
        frames=tmp_path / "work" / "v" / "capture" / "frames",
        dashboard=DASH,
        api_port=28400,
        dashboard_port=28401,
        redactor=director.redaction.Redactor(),
        forbidden=(),
        work=guard.WorkRoot(tmp_path / "work"),
        resolve=resolve,
    )
    made.install()
    made.check_needles = lambda: None
    made.draw_cursor = lambda: None
    made.ring = lambda box: None
    made.recorder.start = lambda: None
    made.recorder.stop = lambda: None
    made.beat = lambda scene, index, beat: None
    return made, page


def test_an_experiment_of_scene_opens_the_experiments_own_page_by_its_id(tmp_path):
    asked: List[str] = []
    made, page = a_director(
        tmp_path, resolve=lambda name: asked.append(name) or EXPERIMENT
    )
    made.scene(a_scene(experiment_of=NAME))
    assert asked == [NAME]
    assert page.visits == [f"{DASH}/experiments/{EXPERIMENT}"]
    assert made.tally.scenes_run == ["start"]
    assert made.tally.apps["dashboard"] == {
        "answers_400": [],
        "failed": [],
        "unanswered": [],
    }


def test_an_experiment_of_scene_with_no_lookup_is_refused(tmp_path):
    made, page = a_director(tmp_path, resolve=None)
    with pytest.raises(
        director.CaptureFailed, match="gate 12: scene start: no experiment lookup"
    ):
        made.scene(a_scene(experiment_of=NAME))
    assert page.visits == []


# ---------------------------------------------------------------------------
# The run's clear: the id, the GET, the PUT, the answer
# ---------------------------------------------------------------------------


def opener_answering(answers: Dict[str, Tuple[int, Any]], seen: List[Any]):
    """The network, stood in for: each request kept, and answered by its method."""

    def opener(request):
        seen.append(request)
        status, body = answers[request.get_method()]
        return status, json.dumps(body).encode()

    return opener


def through_send(answers: Dict[str, Tuple[int, Any]], seen: List[Any]):
    """``offcamera.send`` itself, with its network stood in for."""
    return functools.partial(offcamera.send, opener=opener_answering(answers, seen))


@pytest.fixture
def looked_up(monkeypatch):
    """``run.experiment_id`` stood in (the director's own lookup), each call
    kept; ``run._api`` fails the test: the clear looks the id up through
    ``run.experiment_id`` and calls the API through its sender, nothing else."""
    calls: List[Tuple[str, str, str]] = []

    def experiment_id(api_url, token, name):
        calls.append((api_url, token, name))
        return EXPERIMENT

    monkeypatch.setattr(run, "experiment_id", experiment_id)
    monkeypatch.setattr(
        run,
        "_api",
        lambda *args, **kwargs: pytest.fail(
            "run._api was called: the id is looked up through run.experiment_id"
            " and the API is called through the sender only"
        ),
    )
    return calls


def test_the_clear_reads_the_draft_then_sends_null_through_offcamera_send(looked_up):
    seen: List[Any] = []
    kept: List[Any] = []
    lines: List[str] = []
    cleared = run.clear_decision_criteria(
        API,
        TOKEN,
        NAME,
        log=lines.append,
        keep=kept.append,
        send=through_send({"GET": (200, DRAFT), "PUT": (200, CLEARED)}, seen),
    )
    assert looked_up == [(API, TOKEN, NAME)]
    get, put = seen
    assert get.get_method() == "GET"
    assert get.full_url == f"{API}{PATH}"
    assert get.get_header("Authorization") == f"Bearer {TOKEN}"
    assert get.get_header("Content-type") == "application/json"
    assert get.data is None
    assert put.get_method() == "PUT"
    assert put.full_url == f"{API}{PATH}"
    assert put.get_header("Authorization") == f"Bearer {TOKEN}"
    assert put.get_header("Content-type") == "application/json"
    assert put.data == b'{"decision_criteria": null}'
    assert cleared == CRITERIA
    assert kept == [DRAFT, CLEARED]
    assert lines == [
        f"decision criteria cleared off camera for {NAME!r}"
        ' (were {"min_runtime_days": 7, "target_effect": null})'
    ]


def test_with_no_sender_the_clear_sends_through_offcamera_send(monkeypatch, looked_up):
    """``record`` gives no sender, so the default is what clears on every take;
    the other tests hand their own in, and would pass whatever it were."""
    seen: List[Any] = []

    def stand_in(api_url, token, method, path, body, status):
        seen.append((api_url, token, method, path, body, status))
        return 200, DRAFT if method == "GET" else CLEARED

    monkeypatch.setattr(offcamera, "send", stand_in)
    run.clear_decision_criteria(
        API, TOKEN, NAME, log=lambda line: None, keep=lambda answer: None
    )
    assert seen == [
        (API, TOKEN, "GET", PATH, None, 200),
        (API, TOKEN, "PUT", PATH, {"decision_criteria": None}, 200),
    ]


def without(answer: Dict[str, Any], key: str) -> Dict[str, Any]:
    return {k: v for k, v in answer.items() if k != key}


@pytest.mark.parametrize(
    "put, words",
    [
        pytest.param(
            (200, {**CLEARED, "decision_criteria": CRITERIA}),
            "the PUT's answer still holds decision criteria",
            id="still-set",
        ),
        pytest.param(
            (200, without(CLEARED, "decision_criteria")),
            "the PUT's answer has no decision_criteria: the API did not take the"
            " change, so nothing was cleared",
            id="key-absent",
        ),
        pytest.param(
            (200, {**CLEARED, "status": "active"}),
            f"the PUT was answered with {{'id': {EXPERIMENT!r}, 'status':"
            f" 'active'}}, not the draft {EXPERIMENT}",
            id="not-a-draft",
        ),
        pytest.param(
            (200, {**CLEARED, "id": OTHER}),
            f"not the draft {EXPERIMENT}",
            id="another-experiment",
        ),
        pytest.param((200, [CLEARED]), "not the draft", id="not-an-object"),
        pytest.param(
            (400, {"detail": "Cannot update decision_criteria for active"}),
            f"PUT {PATH} was answered 400, not 200: Cannot update decision_criteria",
            id="answered-400",
        ),
    ],
)
def test_an_answer_that_is_not_the_cleared_draft_is_refused(looked_up, put, words):
    seen: List[Any] = []
    with pytest.raises(StackError) as raised:
        run.clear_decision_criteria(
            API,
            TOKEN,
            NAME,
            log=lambda line: pytest.fail(f"logged as cleared: {line}"),
            keep=lambda answer: None,
            send=through_send({"GET": (200, DRAFT), "PUT": put}, seen),
        )
    said = str(raised.value)
    assert said.startswith(f"clear_decision_criteria {NAME!r}: "), said
    assert words in said, said
    assert [request.get_method() for request in seen] == ["GET", "PUT"]


@pytest.mark.parametrize(
    "get, words",
    [
        pytest.param(
            (200, {**DRAFT, "decision_criteria": None}),
            "it has no decision criteria to clear (None): the departure the scene"
            " states would be false",
            id="none-stored",
        ),
        pytest.param(
            (200, without(DRAFT, "decision_criteria")),
            "it has no decision criteria to clear (None)",
            id="no-key-as-before-decision-criteria",
        ),
        pytest.param(
            (200, {**DRAFT, "decision_criteria": {}}),
            "it has no decision criteria to clear ({})",
            id="empty",
        ),
        pytest.param(
            (200, {**DRAFT, "status": "active"}),
            "it is 'active', not a draft: its decision criteria are fixed once it"
            " starts",
            id="started",
        ),
        pytest.param(
            (404, {"detail": "Experiment not found"}),
            f"GET {PATH} was answered 404, not 200: Experiment not found",
            id="answered-404",
        ),
    ],
)
def test_nothing_to_clear_is_refused_before_the_put(looked_up, get, words):
    """With nothing to clear, the departure the scene states would be false:
    refused, and no PUT is sent."""
    seen: List[Any] = []
    with pytest.raises(StackError) as raised:
        run.clear_decision_criteria(
            API,
            TOKEN,
            NAME,
            log=lambda line: pytest.fail(f"logged as cleared: {line}"),
            keep=lambda answer: None,
            send=through_send({"GET": get, "PUT": (200, CLEARED)}, seen),
        )
    said = str(raised.value)
    assert said.startswith(f"clear_decision_criteria {NAME!r}: "), said
    assert words in said, said
    assert [request.get_method() for request in seen] == ["GET"]


# ---------------------------------------------------------------------------
# before_scene and record
# ---------------------------------------------------------------------------


class Incident:
    """Stands in for video 4's incident: every step it is handed."""

    def __init__(self):
        self.ran: List[str] = []

    def step(self, item, director):
        self.ran.append(type(item).__name__)


def before(clear: Any, incident: Any = None) -> SimpleNamespace:
    made = SimpleNamespace(where="")
    run.before_scene(
        board().scenes[1],
        users=None,
        warm=lambda name: pytest.fail("no results are warmed"),
        stack=None,
        director=made,
        redactor=None,
        read_keys=[],
        log=lambda line: None,
        incident=incident,
        clear=clear,
    )
    return made


def test_before_its_scene_the_clear_runs_off_camera():
    cleared: List[str] = []
    made = before(cleared.append)
    assert cleared == [NAME]
    assert made.where == "scene start, off camera"


def test_the_clear_runs_ahead_of_the_incidents_fallback():
    """In a video with an incident, a step ``before_scene`` does not know goes
    to the incident, which ignores what it does not know; the clear is
    dispatched first."""
    cleared: List[str] = []
    incident = Incident()
    before(cleared.append, incident)
    assert cleared == [NAME]
    assert incident.ran == []


@pytest.mark.parametrize("incident", [None, Incident()], ids=["alone", "incident"])
def test_a_clear_with_nothing_to_run_it_is_refused_never_skipped(incident):
    with pytest.raises(
        StackError,
        match="scene start: clear_decision_criteria is given nothing to run it",
    ):
        before(None, incident)


def capture_source(name: str) -> str:
    source = Path(run.__file__).read_text(encoding="utf-8")
    return source.split(f"def {name}(", 1)[1].split("\ndef ", 1)[0]


def test_record_hands_before_scene_the_real_clear():
    """``record`` needs a browser, so its wiring is read from the source: the
    clear on the stack's API with the run's token and log, each answer to the
    run's redactor; and ``before_scene`` dispatches it ahead of the incident."""
    body = " ".join(capture_source("record").split())
    assert (
        "clear=lambda name: clear_decision_criteria( stack.api_url, token, name,"
        " log=log, keep=lambda answer: redaction.register_credentials( answer,"
        " redactor ), ),"
    ) in body
    scene_steps = capture_source("before_scene")
    assert scene_steps.index("clear(item.clear_decision_criteria)") < (
        scene_steps.index("if incident is None:")
    )
