"""The Deploy and Rollback Slack steps on slackapi/slack-github-action v4.1.0.

v4 has no ``channel-id`` and no ``slack-message``: the step takes ``method``,
``token`` and a ``payload`` it parses as YAML. Two properties are pinned here:

* every ``with`` key of the four steps is an input v4.1.0's ``action.yml``
  declares (the names are copied below; no network in the test), because
  actionlint does not know this action's inputs and a v1 input left behind
  would give a step with no message and no channel;
* the message text cannot change the channel, the method or the set of keys:
  each payload is rendered the way Actions renders it, for awkward values of
  every input the message reads, parsed as YAML, and compared with the
  message it is meant to carry.

The renderer below handles only the expression forms these payloads use.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DEPLOY = WORKFLOWS / "deploy.yml"
ROLLBACK = WORKFLOWS / "rollback.yml"

if not DEPLOY.is_file() or not ROLLBACK.is_file():
    pytest.skip("this tree has no deploy workflows", allow_module_level=True)

ACTION = "slackapi/slack-github-action@v4.1.0"

#: The inputs v4.1.0's action.yml declares (read from the tag, 2026-11).
V4_INPUTS = frozenset(
    {
        "api",
        "errors",
        "method",
        "payload",
        "payload-delimiter",
        "payload-file-path",
        "payload-templated",
        "proxy",
        "retries",
        "token",
        "webhook",
        "webhook-type",
    }
)

#: workflow, job, step name
STEPS = [
    pytest.param(DEPLOY, "deploy", "Notify deployment started", id="deploy-started"),
    pytest.param(DEPLOY, "deploy", "Notify deployment result", id="deploy-result"),
    pytest.param(
        ROLLBACK, "rollback", "Notify rollback started", id="rollback-started"
    ),
    pytest.param(ROLLBACK, "rollback", "Notify rollback result", id="rollback-result"),
]


def _step(path: Path, job: str, name: str) -> dict:
    steps = yaml.safe_load(path.read_text())["jobs"][job]["steps"]
    (found,) = [s for s in steps if s.get("name") == name]
    return found


# --- a small evaluator for the expression forms the payloads use ------------------


class _Expr:
    """`${{ ... }}` as Actions evaluates it: `||`, `&&`, `==`, `!=`, calls of
    format, toJSON and fromJSON, string literals ('' is a quote), dotted names
    read from a context. A name the context lacks is the empty string."""

    TOKEN = re.compile(
        r"\s*(?:(?P<str>'(?:[^']|'')*')"
        r"|(?P<name>[A-Za-z_][\w-]*(?:\.[A-Za-z_][\w-]*)*)"
        r"|(?P<op>&&|\|\||==|!=|\(|\)|,)"
        r"|(?P<end>\}\}))"
    )

    def __init__(self, text: str, start: int, ctx: dict[str, Any]):
        self.text = text
        self.pos = start
        self.ctx = ctx
        self.tok: tuple[str, str] | None = None
        self._advance()

    def _advance(self) -> None:
        m = self.TOKEN.match(self.text, self.pos)
        if not m:
            raise ValueError(f"cannot read {self.text[self.pos : self.pos + 40]!r}")
        self.pos = m.end()
        kind = m.lastgroup
        assert kind is not None
        self.tok = (kind, m.group(kind))

    def _take(self, value: str | None = None) -> str:
        assert self.tok is not None
        kind, got = self.tok
        if value is not None and got != value:
            raise ValueError(f"expected {value!r}, got {got!r}")
        self._advance()
        return got

    def _is(self, value: str) -> bool:
        return self.tok is not None and self.tok[0] == "op" and self.tok[1] == value

    def parse(self) -> Any:
        value = self._or()
        assert self.tok is not None and self.tok[0] == "end", self.tok
        return value

    def _or(self) -> Any:
        left = self._and()
        while self._is("||"):
            self._take()
            right = self._and()
            left = left if self._truthy(left) else right
        return left

    def _and(self) -> Any:
        left = self._eq()
        while self._is("&&"):
            self._take()
            right = self._eq()
            left = right if self._truthy(left) else left
        return left

    def _eq(self) -> Any:
        left = self._primary()
        if self._is("==") or self._is("!="):
            op = self._take()
            right = self._primary()
            same = self._text(left).lower() == self._text(right).lower()
            return same if op == "==" else not same
        return left

    def _primary(self) -> Any:
        assert self.tok is not None
        kind, got = self.tok
        if kind == "str":
            self._take()
            return got[1:-1].replace("''", "'")
        if kind == "op" and got == "(":
            self._take()
            value = self._or()
            self._take(")")
            return value
        if kind == "name":
            self._take()
            if self._is("("):
                self._take()
                args = []
                if not self._is(")"):
                    args.append(self._or())
                    while self._is(","):
                        self._take()
                        args.append(self._or())
                self._take(")")
                return self._call(got, args)
            return {"true": True, "false": False, "null": None}.get(
                got, self.ctx.get(got, "")
            )
        raise ValueError(f"unexpected {got!r}")

    @staticmethod
    def _truthy(value: Any) -> bool:
        return value not in (None, False, 0, "")

    @staticmethod
    def _text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    def _call(self, name: str, args: list[Any]) -> Any:
        if name == "toJSON":
            return json.dumps(args[0], ensure_ascii=False, indent=2)
        if name == "fromJSON":
            return json.loads(args[0])
        if name == "format":
            template = self._text(args[0])
            values = [self._text(a) for a in args[1:]]

            def one(m: re.Match[str]) -> str:
                if m.group(0) in ("{{", "}}"):
                    return m.group(0)[0]
                return values[int(m.group(1))]

            return re.sub(r"\{\{|\}\}|\{(\d+)\}", one, template)
        raise ValueError(f"unknown function {name}")


def render(template: str, ctx: dict[str, Any]) -> str:
    """Replace every ${{ expression }} in the template, once, left to right."""
    out, pos = [], 0
    while True:
        at = template.find("${{", pos)
        if at < 0:
            out.append(template[pos:])
            return "".join(out)
        out.append(template[pos:at])
        expr = _Expr(template, at + 3, ctx)
        out.append(_Expr._text(expr.parse()))
        pos = expr.pos


def references(template: str) -> list[str]:
    """The context names a template's expressions read."""
    names = re.findall(
        r"\b(?:inputs|github|job)\.[\w-]+|\bsteps\.[\w-]+\.outputs\.[\w-]+", template
    )
    return sorted(set(names))


# --- the message each step is meant to carry (written out, not derived) ----------


def _alarms(c: dict[str, Any]) -> str:
    return " -- ALARMS OVERRIDDEN, unwatched" if c["inputs.override_alarms"] else ""


def _deploy_started(c: dict[str, Any]) -> str:
    core = (
        " (warning: unsigned compliance audit log)"
        if c["inputs.profile"] == "core"
        else ""
    )
    return (
        f"*{c['inputs.environment']} deployment starting{_alarms(c)}*\n"
        f"Version: `{c['inputs.version']}`\n"
        f"Profile: `{c['inputs.profile']}`{core}\n"
        f"Triggered by: {c['github.actor']}\n"
    )


def _deploy_result(c: dict[str, Any]) -> str:
    return (
        f"*{c['inputs.environment']} deployment {c['job.status']}{_alarms(c)}*: "
        f"`{c['inputs.version']}` ({c['inputs.profile']})\n"
        f"API: {c['steps.summary.outputs.api_slack'] or 'see the run summary'}\n"
        f"Dashboard: {c['steps.dashboard-rollout.outputs.outcome'] or 'not rolled out'}\n"
        f"Deployed by: {c['github.actor']}\n"
        f"Run: {c['github.server_url']}/{c['github.repository']}"
        f"/actions/runs/{c['github.run_id']}\n"
    )


def _rollback_started(c: dict[str, Any]) -> str:
    return (
        f"*{c['inputs.environment']} ROLLBACK initiated* (warning)\n"
        f"Reason: {c['inputs.reason']}\n"
        f"Rolling back to: `{c['steps.shown.outputs.target']}`\n"
        f"Dashboard: `{c['steps.shown.outputs.dashboard'] or 'left as it is'}`\n"
        f"Triggered by: {c['github.actor']}\n"
    )


def _rollback_result(c: dict[str, Any]) -> str:
    headline = c["steps.summary.outputs.slack"] or (
        f"{c['inputs.environment']}: outcome unknown ({c['job.status']}); see the run"
    )
    return (
        f"*Rollback of {headline}*\n"
        f"Task definition: `{c['steps.shown.outputs.target'] or 'not read'}`\n"
        f"Triggered by: {c['github.actor']}\n"
        f"Run: {c['github.server_url']}/{c['github.repository']}"
        f"/actions/runs/{c['github.run_id']}\n"
    )


MESSAGES: dict[str, Callable[[dict[str, Any]], str]] = {
    "Notify deployment started": _deploy_started,
    "Notify deployment result": _deploy_result,
    "Notify rollback started": _rollback_started,
    "Notify rollback result": _rollback_result,
}

PLAIN = {
    "inputs.environment": "staging",
    "inputs.version": "v0.49.0",
    "inputs.profile": "full",
    "inputs.override_alarms": False,
    "inputs.reason": "bad release",
    "github.actor": "octocat",
    "github.server_url": "https://github.com",
    "github.repository": "Controlvar/controlvar",
    "github.run_id": "123456",
    "job.status": "success",
    "steps.summary.outputs.api_slack": "staging: API on v0.49.0",
    "steps.summary.outputs.slack": "staging: ROLLED BACK: API on :41",
    "steps.dashboard-rollout.outputs.outcome": "rolled out",
    "steps.shown.outputs.target": "experimentation-backend-staging:41",
    "steps.shown.outputs.dashboard": "experimentation-dashboard-staging:7",
}

#: Values a person typing into a dispatch form, or a step output, could hold.
AWKWARD = [
    "x\nchannel: C0000000000",
    "x\r\nmethod: files.upload",
    "a: b",
    "say \"hi\" and 'bye'",
    "# not a comment",
    "- not a list",
    "{{ secrets.SLACK_BOT_TOKEN }}",
    "${{ github.token }}",
    "{0} {1} }}",
    "back\\slash \\n \\u0041",
    "text: |\n  more",
    "ünï ☃\ttab",
    "",
]


def _contexts(references_: list[str]) -> list[dict[str, Any]]:
    out = [dict(PLAIN)]
    out.append({**PLAIN, "inputs.override_alarms": True, "inputs.profile": "core"})
    out.append({**PLAIN, "steps.summary.outputs.slack": "", "job.status": "failure"})
    for name in references_:
        for value in AWKWARD:
            out.append({**PLAIN, name: value})
    # every free-text name awkward at once
    free = [n for n in references_ if n in PLAIN and not isinstance(PLAIN[n], bool)]
    for value in AWKWARD:
        out.append({**PLAIN, **dict.fromkeys(free, value)})
    return out


# --- G2: the input names ---------------------------------------------------------


@pytest.mark.parametrize(("path", "job", "name"), STEPS)
def test_each_step_passes_only_inputs_v4_declares(path, job, name):
    step = _step(path, job, name)
    assert step["uses"] == ACTION, step["uses"]
    assert set(step["with"]) <= V4_INPUTS, sorted(set(step["with"]) - V4_INPUTS)
    assert set(step["with"]) == {"method", "token", "errors", "payload"}, step["with"]
    assert step["with"]["method"] == "chat.postMessage"
    assert step["with"]["token"] == "${{ secrets.SLACK_BOT_TOKEN }}"
    # Without it v4 answers success to a rejected token.
    assert step["with"]["errors"] is True


def test_the_pinned_v4_input_names_are_what_the_checks_reject():
    """The check itself: a v1 input is outside the set."""
    assert {"channel-id", "slack-message"}.isdisjoint(V4_INPUTS)


# --- G3: the text cannot change the channel --------------------------------------


@pytest.mark.parametrize(("path", "job", "name"), STEPS)
def test_the_message_text_cannot_change_the_channel(path, job, name):
    payload = _step(path, job, name)["with"]["payload"]
    names = references(payload)
    assert names, "the payload reads nothing: the check would be vacuous"
    contexts = _contexts(names)
    assert len(contexts) > 20
    for ctx in contexts:
        parsed = yaml.safe_load(render(payload, ctx))
        assert isinstance(parsed, dict), parsed
        assert set(parsed) == {"channel", "text"}, (sorted(parsed), ctx)
        assert parsed["channel"] == "#deployments"
        assert parsed["text"] == MESSAGES[name](ctx), ctx


def test_the_renderer_itself_follows_actions_on_the_forms_used():
    ctx = {"a": "x", "b": "", "t": True}
    assert render("${{ a || 'y' }}", ctx) == "x"
    assert render("${{ b || 'y' }}", ctx) == "y"
    assert render("${{ t && 'on' || 'off' }}", ctx) == "on"
    assert render("${{ a == 'X' && 'eq' || 'ne' }}", ctx) == "eq"
    assert render("${{ format('{0}-{1}', a, 'q''r') }}", ctx) == "x-q'r"
    assert render("${{ toJSON(format('{0}', 'l1\nl2')) }}", ctx) == '"l1\\nl2"'
    assert render("${{ fromJSON('\"a\\nb\"') }}", ctx) == "a\nb"
    assert render("k: ${{ toJSON(a) }}", {"a": 'q"\n'}) == 'k: "q\\"\\n"'


def test_an_unquoted_text_is_what_the_check_rejects():
    """The plant, in the test: text written without toJSON lets a value in."""
    unsafe = 'channel: "#deployments"\ntext: ${{ inputs.reason }}'
    parsed = yaml.safe_load(render(unsafe, {"inputs.reason": "x\nchannel: C0"}))
    assert parsed["channel"] == "C0"
