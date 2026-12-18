"""ShopLab's landing page split: what its source keeps true.

``demo/shoplab/src/proxy.ts`` (Next.js 16's name for middleware) splits ``/promo`` by a
split URL test with a server API key read from ``CONTROLVAR_SERVER_API_KEY``. Next.js
puts every ``NEXT_PUBLIC_`` setting, and anything a page imports, into the bundle a
browser loads, so these hold the key to the server: it is read once, in
``src/lib/server/controlvar.ts``, never under a ``NEXT_PUBLIC_`` name, and only the proxy
and the API routes import ``src/lib/server``. They read the source, so they run in the
unit job; each check is shown to fire on a planted copy.

Reads the app's files only; no build, no network, no database.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
SHOPLAB = REPO_ROOT / "demo" / "shoplab"
KEY_NAME = "CONTROLVAR_SERVER_API_KEY"
KEY_READ = f"process.env.{KEY_NAME}"
CONTROLVAR = "src/lib/server/controlvar.ts"
SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
PUBLIC_SERVER_NAME = re.compile(r"NEXT_PUBLIC_\w*SERVER\w*")
IMPORT = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*\(\s*|\brequire\s*\(\s*|^\s*import\s+)['"]([^'"]+)['"]""",
    re.M,
)
MATCHER = re.compile(r"\bmatcher\s*:\s*(\[[^\]]*\]|[^,\n}]+)")
CONSTANTS = {
    "LANDING_EXPERIMENT_KEY": "shoplab_landing_page",
    "SIGNUP_EVENT": "newsletter_signup",
}


def _is_test(relative: str) -> bool:
    return "/__tests__/" in f"/{relative}" or "/__mocks__/" in f"/{relative}"


def sources(root: Path) -> dict[str, str]:
    """Every script under ``src``, by its path from the app's root."""
    found = {}
    for path in sorted((root / "src").rglob("*")):
        if path.is_file() and path.suffix in SUFFIXES:
            found[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    return found


def proxy_file(root: Path) -> list[str]:
    problems = []
    if not (root / "src" / "proxy.ts").is_file():
        problems.append("src/proxy.ts is missing")
    for where in (root, root / "src"):
        problems += [
            f"{p.relative_to(root).as_posix()}: Next.js 16 refuses a middleware file beside proxy"
            for p in sorted(where.glob("middleware.*"))
        ]
    return problems


def one_read(root: Path) -> list[str]:
    problems = []
    reads = []
    for name, text in sources(root).items():
        if _is_test(name):
            continue
        reads += [name] * text.count(KEY_READ)
        if KEY_NAME in text and name != CONTROLVAR:
            problems.append(f"{name} names {KEY_NAME}")
    if reads != [CONTROLVAR]:
        problems.append(f"{KEY_READ} is read in {reads}, not once in {CONTROLVAR}")
    config = root / "next.config.js"
    if config.is_file() and KEY_NAME in config.read_text(encoding="utf-8"):
        problems.append(f"next.config.js names {KEY_NAME}")
    return problems


def no_public_server_name(root: Path) -> list[str]:
    texts = dict(sources(root))
    for name in (".env.example", "next.config.js", "Dockerfile"):
        if (root / name).is_file():
            texts[name] = (root / name).read_text(encoding="utf-8")
    return [
        f"{name}: {match}"
        for name, text in texts.items()
        for match in PUBLIC_SERVER_NAME.findall(text)
    ]


def server_importers(root: Path) -> list[str]:
    problems = []
    for name, text in sources(root).items():
        if _is_test(name) or name.startswith("src/lib/server/"):
            continue
        if name == "src/proxy.ts" or name.startswith("src/pages/api/"):
            continue
        for target in IMPORT.findall(text):
            if "lib/server" in target:
                problems.append(f"{name} imports {target}")
    return problems


def matcher(root: Path) -> list[str]:
    proxy = root / "src" / "proxy.ts"
    if not proxy.is_file():
        return ["src/proxy.ts is missing"]
    found = MATCHER.findall(proxy.read_text(encoding="utf-8"))
    if len(found) != 1:
        return [f"src/proxy.ts has {len(found)} matchers"]
    entries = re.findall(r"""['"]([^'"]*)['"]""", found[0])
    if not found[0].strip().startswith("[") or entries != ["/promo"]:
        return [f"the matcher is {found[0].strip()}, not ['/promo']"]
    return []


def constants(root: Path) -> list[str]:
    text = (root / CONTROLVAR).read_text(encoding="utf-8")
    problems = []
    for constant, value in CONSTANTS.items():
        written = re.findall(rf"export const {constant} = '([^']*)';", text)
        if written != [value]:
            problems.append(f"{constant} is {written}, not {value!r}")
    return problems


CHECKS = {
    "proxy-file": proxy_file,
    "one-read": one_read,
    "no-public-server-name": no_public_server_name,
    "server-importers": server_importers,
    "matcher": matcher,
    "constants": constants,
}


def test_the_checks_read_the_app_s_source():
    names = set(sources(SHOPLAB))
    assert {"src/proxy.ts", CONTROLVAR, "src/pages/api/newsletter.ts"} <= names
    assert "src/pages/promo.tsx" in names and "src/pages/promo-b.tsx" in names


@pytest.mark.parametrize("check", sorted(CHECKS))
def test_the_landing_page_split_keeps_the_server_key_on_the_server(check):
    assert CHECKS[check](SHOPLAB) == []


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "shoplab"
    shutil.copytree(SHOPLAB / "src", root / "src")
    for name in (".env.example", "next.config.js", "Dockerfile"):
        shutil.copy2(SHOPLAB / name, root / name)
    return root


def _edit(root: Path, relative: str, old: str, new: str) -> None:
    path = root / relative
    text = path.read_text(encoding="utf-8")
    assert old in text, (relative, old)
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _plant_middleware(root: Path) -> None:
    (root / "src" / "middleware.ts").write_text("export function middleware() {}\n")


def _plant_no_proxy(root: Path) -> None:
    (root / "src" / "proxy.ts").unlink()


def _plant_second_read(root: Path) -> None:
    _edit(
        root,
        "src/pages/promo.tsx",
        "export default",
        f"const key = {KEY_READ};\nexport default",
    )


def _plant_name_in_env(root: Path) -> None:
    _edit(
        root,
        "src/lib/env.ts",
        "export const API_KEY",
        f"// {KEY_NAME}\nexport const API_KEY",
    )


def _plant_name_in_config(root: Path) -> None:
    _edit(
        root,
        "next.config.js",
        "module.exports = {",
        f"module.exports = {{ env: {{ k: process.env.{KEY_NAME} }},",
    )


def _plant_public_name(root: Path) -> None:
    _edit(
        root, CONTROLVAR, KEY_READ, "process.env.NEXT_PUBLIC_CONTROLVAR_SERVER_API_KEY"
    )


def _plant_public_name_in_env_example(root: Path) -> None:
    with (root / ".env.example").open("a", encoding="utf-8") as stream:
        stream.write("NEXT_PUBLIC_CONTROLVAR_SERVER_API_KEY=\n")


def _plant_page_import(root: Path) -> None:
    _edit(
        root,
        "src/pages/promo.tsx",
        "import React",
        "import { serverApiKey } from '@/lib/server/controlvar';\nimport React",
    )


def _plant_relative_import(root: Path) -> None:
    _edit(
        root,
        "src/components/NewsletterSignup.tsx",
        "import React",
        "import { SIGNUP_EVENT } from '../lib/server/controlvar';\nimport React",
    )


def _plant_wider_matcher(root: Path) -> None:
    _edit(
        root, "src/proxy.ts", "matcher: ['/promo']", "matcher: ['/promo', '/promo-b']"
    )


def _plant_every_path(root: Path) -> None:
    _edit(root, "src/proxy.ts", "matcher: ['/promo']", "matcher: '/:path*'")


def _plant_experiment_key(root: Path) -> None:
    _edit(root, CONTROLVAR, "'shoplab_landing_page'", "'shoplab_landing'")


def _plant_event(root: Path) -> None:
    _edit(root, CONTROLVAR, "'newsletter_signup'", "'signup'")


@pytest.mark.parametrize(
    "check,plant,needle",
    [
        ("proxy-file", _plant_middleware, "src/middleware.ts"),
        ("proxy-file", _plant_no_proxy, "src/proxy.ts is missing"),
        ("one-read", _plant_second_read, "src/pages/promo.tsx"),
        ("one-read", _plant_name_in_env, "src/lib/env.ts names"),
        ("one-read", _plant_name_in_config, "next.config.js names"),
        (
            "no-public-server-name",
            _plant_public_name,
            "NEXT_PUBLIC_CONTROLVAR_SERVER_API_KEY",
        ),
        ("no-public-server-name", _plant_public_name_in_env_example, ".env.example"),
        (
            "server-importers",
            _plant_page_import,
            "src/pages/promo.tsx imports @/lib/server/controlvar",
        ),
        (
            "server-importers",
            _plant_relative_import,
            "src/components/NewsletterSignup.tsx imports",
        ),
        ("matcher", _plant_wider_matcher, "not ['/promo']"),
        ("matcher", _plant_every_path, "not ['/promo']"),
        ("constants", _plant_experiment_key, "LANDING_EXPERIMENT_KEY"),
        ("constants", _plant_event, "SIGNUP_EVENT"),
    ],
)
def test_each_check_refuses_a_planted_copy(tmp_path, check, plant, needle):
    root = _copy(tmp_path)
    assert CHECKS[check](root) == []
    plant(root)
    found = "\n".join(CHECKS[check](root))
    assert needle in found, found
