"""Each number on the Turning a Flag Off page is read from its SDK's own source (#1519).

``docs/feature-flags/kill-switch.md`` says how long a flag turned off takes to
reach each client. Every number on it is a unit of its claims registry, and the
test holding the unit reads the number from the SDK's source, never from the
page. A default that moves fails here until the expected value below, and the
page with it, move too:

* ``CACHE_DEFAULTS`` has one entry per directory under ``sdk/``: the source
  file, an anchored regular expression whose group ``value`` is the number, and
  the number as the page states it, in that SDK's own unit. Each expression
  must match exactly once: no match is a renamed or moved constant, and two is
  an expression that no longer says which one it reads.
* ``USES`` holds the lines where a client takes a constant as its default
  (``config.cacheTtlMs ?? DEFAULT_CACHE_TTL_MS``) and where the edge adapters
  pass the caller's KV lifetime on, so a default written in place of the
  constant fails too.
* The directories under ``sdk/``, except the MCP server's and the visual
  script's (``NOT_AN_SDK``: neither keeps a flag answer), are exactly the table's keys plus
  ``NO_CONSTANT_OF_ITS_OWN``, which is empty: both OpenFeature providers carry
  their own 300-second default, so each is a row. A new SDK fails here until
  the page has a row for it.
* ``CLEAR`` is the method the page names for clearing each SDK's cache, found
  the same way; the Go SDK has none, and its absence is checked.
* The headline figures are derived from the rows, not typed: every SDK but the
  edge SDK keeps an answer 5 minutes, the edge SDK 1. With a KV store the edge
  figure is the in-memory lifetime plus the KV entry's lifetime, both read from
  the source; the refill that gives a KV hit a fresh in-memory lifetime is
  pinned too, since a refill with the remaining lifetime would halve it.
* ``LOCAL`` holds the local-evaluation timings of the two SDKs that evaluate
  locally: the refresh interval, its minimum and jitter, the backoff cap, and
  the wait after a refusal.
* ``RELAY`` holds the same timings of the flag relay's own polls (relay/), and
  the two figures the page derives from them: a flag the relay answers itself
  reaches it within 33 seconds, and an SDK in server mode behind it within
  that plus its cache lifetime, 5 minutes 33 seconds.
* The figures of "Making it faster" are derived the same way: 5.5 and 10.5
  seconds, the edge SDK's KV floor, about 500 users an address, 60 times.
* The dashboard's rollback texts say "5 minutes" too (#2747): the last section
  reads the sentence from the dashboard's source and the number from the SDKs'.

Plain file reads only: ``scripts/core_build.sh``'s copy has no ``.git``. The
file reads no page and matches no ``DOCS_READER`` pattern, so the docs-only gate
does not class it as a reader of documentation, and a claim may name its tests
with ``test:``.
"""

from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[4]
SDK = REPO_ROOT / "sdk"
RELAY_SOURCE = REPO_ROOT / "relay" / "controlvar_relay"
DASHBOARD = REPO_ROOT / "frontend" / "src"

#: Seconds in one unit of a number as the source writes it.
MS = Fraction(1, 1000)
SECONDS = Fraction(1)
MINUTES = Fraction(60)


@dataclass(frozen=True)
class Pin:
    """A number in an SDK's source, and the number the page states for it."""

    path: str  # under sdk/
    pattern: str  # re.MULTILINE, anchored; group "value" is the number
    stated: int  # as the page states it, in ``unit``
    unit: Fraction = SECONDS


def matches(path: str, pattern: str) -> List[re.Match]:
    text = (SDK / path).read_text(encoding="utf-8")
    return list(re.finditer(pattern, text, re.MULTILINE))


def read_once(path: str, pattern: str) -> re.Match:
    found = matches(path, pattern)
    assert len(found) == 1, (
        f"sdk/{path}: {pattern!r} matched {len(found)} times, not once: the"
        " default moved or the expression no longer says which one it reads"
    )
    return found[0]


def number(match: re.Match, group: str = "value") -> Fraction:
    return Fraction(match.group(group).replace("_", ""))


def seconds(pin: Pin) -> Fraction:
    return number(read_once(pin.path, pin.pattern)) * pin.unit


#: The cache lifetime default of each SDK, as the page's table states it.
CACHE_DEFAULTS: Dict[str, Tuple[Pin, ...]] = {
    "js": (
        Pin(
            "js/src/client.ts",
            r"^const DEFAULT_CACHE_TTL_MS = (?P<value>[0-9_]+);$",
            300000,
            MS,
        ),
    ),
    "react": (
        Pin(
            "react/src/client/ExperimentationClient.ts",
            r"^ +const ttl = config\.cacheTtlMs \?\? (?P<value>[0-9_]+);$",
            300000,
            MS,
        ),
    ),
    "react-native": (
        Pin(
            "react-native/src/client.ts",
            r"^const DEFAULT_CACHE_TTL_MS = (?P<value>[0-9_]+);",
            300000,
            MS,
        ),
    ),
    "python": (
        Pin(
            "python/controlvar/client.py",
            r"^ +cache_ttl_seconds: float = (?P<value>[0-9_.]+),$",
            300,
        ),
    ),
    "go": (
        Pin(
            "go/config.go",
            r"^\t+CacheTTL: +(?P<value>[0-9]+) \* time\.Minute,$",
            5,
            MINUTES,
        ),
    ),
    "java": (
        Pin(
            "java/core/src/main/java/com/controlvar/sdk/config/SdkConfig.java",
            r"^ +private long cacheTtlMs = (?P<value>[0-9_]+)L;",
            300000,
            MS,
        ),
        Pin(
            "java/spring-boot-starter/src/main/java/com/controlvar/sdk/spring/ExperimentationProperties.java",
            r"^ +private int cacheTtlSeconds = (?P<value>[0-9]+);$",
            300,
        ),
    ),
    "dotnet": (
        Pin(
            "dotnet/src/Controlvar/SdkConfig.cs",
            r"^ +public int CacheTtlSeconds \{ get; init; \} = (?P<value>[0-9]+);$",
            300,
        ),
    ),
    "ruby": (
        Pin(
            "ruby/lib/controlvar/config.rb",
            r"^ +def initialize\(base_url: nil, api_key: nil, cache_ttl: (?P<value>[0-9]+),",
            300,
        ),
    ),
    "php": (
        Pin(
            "php/src/SdkConfig.php",
            r"^ +public readonly int \$cacheTtl = (?P<value>[0-9]+),$",
            300,
        ),
    ),
    "elixir": (
        Pin(
            "elixir/lib/controlvar/config.ex",
            r"^ +cache_ttl: (?P<value>[0-9_]+),$",
            300,
        ),
    ),
    "ios": (
        Pin(
            "ios/Sources/Controlvar/Models.swift",
            r"^ +cacheTTL: TimeInterval = (?P<value>[0-9]+),\n +enableOfflineFallback: Bool = true$",
            300,
        ),
        # The deprecated initializer, which keeps a default of its own.
        Pin(
            "ios/Sources/Controlvar/Models.swift",
            r"^ +cacheTTL: TimeInterval = (?P<value>[0-9]+),\n +enableLocalEval: Bool$",
            300,
        ),
    ),
    "android": (
        Pin(
            "android/sdk/src/main/kotlin/com/controlvar/android/Models.kt",
            r"^ +val cacheTtlMs: Long = (?P<value>[0-9_]+)L,",
            300000,
            MS,
        ),
    ),
    "flutter": (
        Pin(
            "flutter/lib/src/models.dart",
            r"^ +this\.cacheTtl = const Duration\(minutes: (?P<value>[0-9]+)\),$",
            5,
            MINUTES,
        ),
    ),
    "edge": (
        Pin(
            "edge/src/client.ts",
            r"^const DEFAULT_CACHE_TTL_MS = (?P<value>[0-9_]+);",
            60000,
            MS,
        ),
    ),
    "openfeature": (
        Pin(
            "openfeature/src/ExperimentationProvider.ts",
            r"^const DEFAULT_CACHE_TTL_MS = (?P<value>[0-9_]+);$",
            300000,
            MS,
        ),
    ),
    "openfeature-python": (
        Pin(
            "openfeature-python/src/controlvar_openfeature/provider.py",
            r"^ +cache_ttl: float = (?P<value>[0-9_.]+),$",
            300,
        ),
        Pin(
            "openfeature-python/src/controlvar_openfeature/types.py",
            r"^ +cache_ttl: float = (?P<value>[0-9_.]+)$",
            300,
        ),
    ),
}

#: SDK directories with no cache lifetime of their own (PD-10: empty, or such an
#: SDK only). Both OpenFeature providers have their own, so this is empty.
NO_CONSTANT_OF_ITS_OWN: Tuple[str, ...] = ()

_KT = "android/sdk/src/main/kotlin/com/controlvar/android/ExperimentationClient.kt"
_JAVA = "java/core/src/main/java/com/controlvar/sdk/ExperimentationClient.java"

#: The methods the page names for clearing each SDK's cache: (file, definition).
#: An empty entry is an SDK the page names none for.
CLEAR: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "js": (("js/src/client.ts", r"^  clearCache\(\): void \{$"),),
    "react": (
        ("react/src/client/ExperimentationClient.ts", r"^  clearCache\(\): void \{$"),
        (
            "react/src/context/ExperimentationProvider.tsx",
            r"^export function useExperimentation\(\): ExperimentationContextValue \{$",
        ),
        (
            "react/src/context/ExperimentationProvider.tsx",
            r"^  client: ExperimentationClient;$",
        ),
    ),
    "react-native": (
        ("react-native/src/client.ts", r"^  clearCache\(\): void \{$"),
        ("react-native/src/client.ts", r"^  async clearStorage\(\): Promise<void> \{$"),
    ),
    "python": (
        ("python/controlvar/client.py", r"^    def clear_cache\(self\) -> None:$"),
    ),
    "go": (),
    "java": (
        (_JAVA, r"^    public void clearCache\(\) \{$"),
        (_JAVA, r"^    public void invalidateCache\(String userId, String key\) \{$"),
    ),
    "dotnet": (
        (
            "dotnet/src/Controlvar/ExperimentationClient.cs",
            r"^    public void ClearCache\(\)$",
        ),
    ),
    "ruby": (("ruby/lib/controlvar/client.rb", r"^    def clear_cache$"),),
    "php": (
        (
            "php/src/ExperimentationClient.php",
            r"^    public function clearCache\(\): void$",
        ),
    ),
    "elixir": (
        (
            "elixir/lib/controlvar.ex",
            r"^  def clear_cache\(client\), do: Client\.clear_cache\(client\)$",
        ),
    ),
    "ios": (
        (
            "ios/Sources/Controlvar/ExperimentationClient.swift",
            r"^    public func clearCache\(\) \{$",
        ),
    ),
    "android": (
        (_KT, r"^    fun clearCache\(\) \{$"),
        (_KT, r"^    fun invalidateCache\(userId: String, key: String\) \{$"),
    ),
    "flutter": (("flutter/lib/src/client.dart", r"^  void clearCache\(\) \{$"),),
    "edge": (("edge/src/client.ts", r"^  clearCache\(\): void \{$"),),
    # provider.client.clearCache(): the provider's public client, a JS SDK client.
    "openfeature": (
        (
            "openfeature/src/ExperimentationProvider.ts",
            r"^  readonly client: ExperimentationClient;$",
        ),
        ("js/src/client.ts", r"^  clearCache\(\): void \{$"),
    ),
    # provider.client.clear_cache(): the provider's client property, a Python SDK client.
    "openfeature-python": (
        (
            "openfeature-python/src/controlvar_openfeature/provider.py",
            r"^    @property\n    def client\(self\) -> ExperimentationClient:$",
        ),
        ("python/controlvar/client.py", r"^    def clear_cache\(self\) -> None:$"),
    ),
}

#: Where each client takes its constant as the default, and where the edge
#: adapters hand the caller's KV lifetime on (undefined unless set, so the
#: store's default follows ``cacheTtlMs``): (id, file, line). A literal written
#: in place of the constant at any of these would leave the constant, and the
#: rows above, unchanged.
USES: Tuple[Tuple[str, str, str], ...] = (
    (
        "react-native",
        "react-native/src/client.ts",
        r"^    this\.cacheTtlMs = config\.cacheTtlMs \?\? DEFAULT_CACHE_TTL_MS;$",
    ),
    (
        "edge",
        "edge/src/client.ts",
        r"^    this\.cacheTtlMs = config\.cacheTtlMs \?\? DEFAULT_CACHE_TTL_MS;$",
    ),
    (
        "openfeature",
        "openfeature/src/ExperimentationProvider.ts",
        r"^      cacheTtlMs: options\.cacheTtlMs \?\? DEFAULT_CACHE_TTL_MS,$",
    ),
    (
        "edge-cloudflare-kv",
        "edge/src/adapters/cloudflare.ts",
        r"^      \(config\.kvNamespace \? new CloudflareKvStore\(config\.kvNamespace,"
        r" config\.kvTtlSeconds\) : undefined\);$",
    ),
    (
        "edge-deno-kv",
        "edge/src/adapters/deno.ts",
        r"^    const store = config\.store \?\? \(config\.kv \? new DenoKvStore\(config\.kv,"
        r" config\.kvTtlMs\) : undefined\);$",
    ),
)

#: What the page's headline states: every SDK but the edge SDK serves a change
#: within 5 minutes, the edge SDK within 1.
REMOTE_SECONDS = 5 * 60
EDGE_SECONDS = 60

#: The edge SDK with a KV store: "about 2" minutes, an entry "up to 60 seconds
#: old" copied into memory "for another 60".
EDGE_WITH_KV_SECONDS = 120
KV_ENTRY_SECONDS = 60

#: Local evaluation: (file, pattern, number as the page states it, unit). The
#: page says 30 seconds, at least 5, up to 5 minutes apart, every 10 minutes.
LOCAL: Dict[str, Dict[str, Pin]] = {
    "js": {
        "refresh": Pin(
            "js/src/local.ts",
            r"^export const DEFAULT_REFRESH_INTERVAL_MS = (?P<value>[0-9_]+);$",
            30,
            MS,
        ),
        "minimum": Pin(
            "js/src/local.ts",
            r"^export const MIN_REFRESH_INTERVAL_MS = (?P<value>[0-9_]+);$",
            5,
            MS,
        ),
        "backoff": Pin(
            "js/src/local.ts",
            r"^export const MAX_BACKOFF_MS = (?P<value>[0-9_]+);$",
            300,
            MS,
        ),
        "refused": Pin(
            "js/src/local.ts",
            r"^export const REFUSED_RETRY_MS = (?P<value>[0-9_]+);$",
            600,
            MS,
        ),
    },
    "python": {
        "refresh": Pin(
            "python/controlvar/local.py",
            r"^DEFAULT_REFRESH_INTERVAL_SECONDS = (?P<value>[0-9_.]+)$",
            30,
        ),
        "minimum": Pin(
            "python/controlvar/local.py",
            r"^MIN_REFRESH_INTERVAL_SECONDS = (?P<value>[0-9_.]+)$",
            5,
        ),
        "backoff": Pin(
            "python/controlvar/local.py",
            r"^MAX_BACKOFF_SECONDS = (?P<value>[0-9_.]+)$",
            300,
        ),
        "refused": Pin(
            "python/controlvar/local.py",
            r"^REFUSED_RETRY_SECONDS = (?P<value>[0-9_.]+)$",
            600,
        ),
    },
}

#: The jitter on the regular refresh, as (file, pattern with groups low and high).
JITTER: Dict[str, Tuple[str, str]] = {
    "js": (
        "js/src/local.ts",
        r"Math\.round\(next\.ms \* \((?P<low>[0-9.]+) \+ Math\.random\(\) \* (?P<span>[0-9.]+)\)\)",
    ),
    "python": (
        "python/controlvar/local.py",
        r"^ +delay \*= random\.uniform\((?P<low>[0-9.]+), (?P<high>[0-9.]+)\)$",
    ),
}

#: "within 33 seconds": the refresh interval at the top of its jitter.
LOCAL_WORST_SECONDS = 33

#: The flag relay's polls: (file under relay/controlvar_relay/, pattern,
#: number as the page states it). The page says 30 seconds, give or take 10%,
#: at least 5, up to 5 minutes apart, every 10 minutes after a refusal.
RELAY: Dict[str, Pin] = {
    "refresh": Pin(
        "settings.py", r"^DEFAULT_REFRESH_INTERVAL_SECONDS = (?P<value>[0-9_]+)$", 30
    ),
    "minimum": Pin(
        "settings.py", r"^MIN_REFRESH_INTERVAL_SECONDS = (?P<value>[0-9_]+)$", 5
    ),
    "backoff": Pin("polls.py", r"^MAX_BACKOFF_SECONDS = (?P<value>[0-9_.]+)$", 300),
    "refused": Pin("polls.py", r"^REFUSED_RETRY_SECONDS = (?P<value>[0-9_.]+)$", 600),
}
RELAY_JITTER = (
    "polls.py",
    r"^ +return self\._interval \* self\._uniform\((?P<low>[0-9.]+), (?P<high>[0-9.]+)\)$",
)
#: "within 33 seconds": a flag the relay answers itself, at the top of the
#: relay's jitter; a local-evaluation SDK through the relay fetches the
#: server's ruleset itself, so its own 33 seconds hold.
RELAY_WORST_SECONDS = 33
#: "5 minutes 33 seconds": an SDK in server mode behind the relay keeps the
#: relay's answer for its cache lifetime.
THROUGH_THE_RELAY_SECONDS = 5 * 60 + 33


def relay_read_once(path: str, pattern: str) -> re.Match:
    """:func:`read_once` for a file of the relay's."""
    text = (RELAY_SOURCE / path).read_text(encoding="utf-8")
    found = list(re.finditer(pattern, text, re.MULTILINE))
    assert len(found) == 1, (
        f"relay/controlvar_relay/{path}: {pattern!r} matched {len(found)} times, not once"
    )
    return found[0]


#: Directories under sdk/ that are not SDKs, with what keeps them out of the
#: table: the MCP server asks the API on every call and keeps no answer, so
#: there is no lifetime to state (``test_the_mcp_server_keeps_no_answer``).
NOT_AN_SDK: Dict[str, str] = {
    "mcp": "the MCP server: it asks the API on every call and keeps no answer",
    "visual": "the visual experiments' browser script: it evaluates no flag",
}


def sdk_directories() -> List[str]:
    return sorted(
        p.name
        for p in SDK.iterdir()
        if p.is_dir() and not p.name.startswith(".") and p.name not in NOT_AN_SDK
    )


def test_the_mcp_server_keeps_no_answer():
    """Nothing in the MCP server's source caches: a cache there would need a
    row and a lifetime on the page like any SDK's."""
    assert (SDK / "mcp").is_dir()
    for path in sorted((SDK / "mcp" / "src").rglob("*.ts")):
        assert "cache" not in path.read_text(encoding="utf-8").lower(), path.name


# ---------------------------------------------------------------------------
# The mechanism
# ---------------------------------------------------------------------------
def test_an_expression_that_matches_nothing_or_twice_is_refused(tmp_path, monkeypatch):
    """The exactly-once rule itself, on a planted file (the positive control
    is the same file with the constant once)."""
    monkeypatch.setattr(sys.modules[__name__], "SDK", tmp_path)
    pin = Pin(
        "x/client.ts", r"^const DEFAULT_CACHE_TTL_MS = (?P<value>[0-9_]+);$", 300000, MS
    )
    (tmp_path / "x").mkdir()
    source = tmp_path / "x" / "client.ts"

    source.write_text("const DEFAULT_CACHE_TTL_MS = 300_000;\n", encoding="utf-8")
    assert seconds(pin) == 300

    source.write_text("const DEFAULT_TTL_MS = 300_000;\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="matched 0 times"):
        seconds(pin)

    source.write_text("const DEFAULT_CACHE_TTL_MS = 300_000;\n" * 2, encoding="utf-8")
    with pytest.raises(AssertionError, match="matched 2 times"):
        seconds(pin)


# ---------------------------------------------------------------------------
# The table
# ---------------------------------------------------------------------------
def test_the_sdk_directories_are_exactly_the_table():
    """A new SDK, or one gone, fails until the page and the table follow."""
    assert not set(NO_CONSTANT_OF_ITS_OWN) & set(CACHE_DEFAULTS)
    assert sdk_directories() == sorted([*CACHE_DEFAULTS, *NO_CONSTANT_OF_ITS_OWN])
    assert sorted(CLEAR) == sorted(CACHE_DEFAULTS)


@pytest.mark.parametrize("sdk", sorted(CACHE_DEFAULTS))
def test_each_sdk_cache_lifetime_is_the_number_the_page_states(sdk):
    for pin in CACHE_DEFAULTS[sdk]:
        found = number(read_once(pin.path, pin.pattern))
        assert found == pin.stated, (
            f"sdk/{pin.path}: the default is {found}, the page states {pin.stated}"
        )


@pytest.mark.parametrize("sdk", sorted(CLEAR))
def test_each_sdk_clears_its_cache_with_the_method_the_page_names(sdk):
    for path, pattern in CLEAR[sdk]:
        read_once(path, pattern)


@pytest.mark.parametrize(
    ("path", "pattern"), [use[1:] for use in USES], ids=[use[0] for use in USES]
)
def test_each_client_takes_the_pinned_constant_as_its_default(path, pattern):
    read_once(path, pattern)


def test_the_go_sdk_has_no_method_that_clears_its_cache():
    """The page says "none: create a new client" for Go."""
    body = read_once(
        "go/client.go", r"^type Client interface \{\n(?P<body>(?:.*\n)*?)\}$"
    ).group("body")
    methods = re.findall(r"^\t(?P<name>[A-Z][A-Za-z]*)\(", body, re.MULTILINE)
    assert "EvaluateFlag" in methods, (
        f"the scan found {methods}: it is broken, not clean"
    )
    assert [m for m in methods if re.search("Cache|Clear|Invalidate|Reset", m)] == []


def test_a_go_cache_ttl_of_zero_or_less_never_expires():
    """The page: ``WithCacheTTL`` (5m); 0 or less never expires."""
    read_once(
        "go/cache.go",
        r"^\tif c\.ttl > 0 && time\.Now\(\)\.After\(entry\.expiresAt\) \{$",
    )
    read_once(
        "go/cache.go",
        r"^// If maxSize <= 0, it defaults to 1\. If ttl <= 0, entries never expire\.$",
    )


def test_the_php_cache_lives_in_the_process():
    """The page: ``cacheTtl`` (300), and never past the PHP process. The cache
    is an array on the client, and nothing in the SDK writes anywhere that
    outlives the process."""
    read_once("php/src/Cache.php", r"^    private array \$store = \[\];$")
    read_once(
        "php/src/ExperimentationClient.php",
        r"^ +\$this->cache += new Cache\(\$config->cacheTtl, \$config->maxCacheSize\);$",
    )
    sources = sorted((SDK / "php" / "src").rglob("*.php"))
    assert len(sources) >= 5, (
        f"the scan found {len(sources)} files: it is broken, not clean"
    )
    persistent = re.compile(
        r"apcu_|\bRedis\b|Memcache|file_put_contents|\$_SESSION|shm_attach|setcookie"
    )
    assert [
        p.name for p in sources if persistent.search(p.read_text(encoding="utf-8"))
    ] == []


def test_every_sdk_but_the_edge_sdk_keeps_an_answer_five_minutes_and_the_edge_sdk_one():
    lifetimes = {
        sdk: {seconds(pin) for pin in pins} for sdk, pins in CACHE_DEFAULTS.items()
    }
    assert lifetimes.pop("edge") == {EDGE_SECONDS}
    assert {
        sdk: life for sdk, life in lifetimes.items() if life != {REMOTE_SECONDS}
    } == {}


def test_the_edge_figure_with_a_kv_store_is_its_two_lifetimes_about_two_minutes():
    """``cacheTtlMs`` plus the KV entry's lifetime, each read from the source.

    A KV hit is copied into memory with a fresh ``cacheTtlMs`` (the refill),
    every write to the store passes ``cacheTtlMs``, and each adapter's
    default KV lifetime follows it: Cloudflare in seconds, rounded up, never
    below its 60-second minimum (``kvTtlSeconds`` overrides it); Deno KV
    exactly (``kvTtlMs`` overrides it). The store's own propagation is not
    modelled and the page gives it no number.
    """
    (memory,) = CACHE_DEFAULTS["edge"]
    in_memory = seconds(memory)
    read_once("edge/src/client.ts", r"^ +this\.flagCache\.set\(cacheKey, stored\);$")
    read_once(
        "edge/src/client.ts",
        r"^ +await this\.store\.put\(key, JSON\.stringify\(value\), this\.cacheTtlMs\);$",
    )

    cloudflare = "edge/src/adapters/cloudflare.ts"
    minimum = number(
        read_once(cloudflare, r"^const KV_MIN_TTL_SECONDS = (?P<value>[0-9]+);$")
    )
    read_once(
        cloudflare,
        r"^ +const seconds = this\.ttlSeconds \?\? Math\.ceil\(ttlMs / 1000\);$",
    )
    read_once(cloudflare, r"expirationTtl: Math\.max\(KV_MIN_TTL_SECONDS, seconds\)")
    cloudflare_entry = max(minimum, Fraction(math.ceil(in_memory)))

    read_once(
        "edge/src/adapters/deno.ts",
        r"^ +await this\.kv\.set\(\[KV_NAMESPACE, key\], value, \{ expireIn: this\.ttlMs \?\? ttlMs \}\);$",
    )
    deno_entry = in_memory

    assert cloudflare_entry == deno_entry == KV_ENTRY_SECONDS
    assert (
        in_memory + cloudflare_entry == in_memory + deno_entry == EDGE_WITH_KV_SECONDS
    )


@pytest.mark.parametrize("sdk", sorted(LOCAL))
def test_local_evaluation_timings_are_the_numbers_the_page_states(sdk):
    for name, pin in LOCAL[sdk].items():
        found = seconds(pin)
        assert found == pin.stated, (
            f"{sdk} {name}: sdk/{pin.path} says {found} s, the page {pin.stated} s"
        )

    path, pattern = JITTER[sdk]
    jitter = read_once(path, pattern)
    low = number(jitter, "low")
    high = low + number(jitter, "span") if sdk == "js" else number(jitter, "high")
    assert (low, high) == (Fraction(9, 10), Fraction(11, 10)), (
        "the page says give or take 10%"
    )
    assert seconds(LOCAL[sdk]["refresh"]) * high == LOCAL_WORST_SECONDS


def test_the_flag_relays_timings_are_the_numbers_the_page_states():
    for name, pin in RELAY.items():
        found = number(relay_read_once(pin.path, pin.pattern)) * pin.unit
        assert found == pin.stated, (
            f"relay {name}: relay/controlvar_relay/{pin.path} says {found} s,"
            f" the page {pin.stated} s"
        )
    jitter = relay_read_once(*RELAY_JITTER)
    low, high = number(jitter, "low"), number(jitter, "high")
    assert (low, high) == (Fraction(9, 10), Fraction(11, 10)), (
        "the page says give or take 10%"
    )
    refresh = number(relay_read_once(RELAY["refresh"].path, RELAY["refresh"].pattern))
    assert refresh * high == RELAY_WORST_SECONDS == LOCAL_WORST_SECONDS
    assert RELAY_WORST_SECONDS + REMOTE_SECONDS == THROUGH_THE_RELAY_SECONDS


def test_the_mobile_sdks_serve_their_stored_answer_offline_by_default():
    """React Native and iOS persist by default; Android and Flutter keep the
    offline store in memory unless given a persistent one."""
    read_once(
        "react-native/src/client.ts",
        r"^ +this\.offlineFallback = config\.offlineFallback \?\? true;$",
    )
    read_once(
        "ios/Sources/Controlvar/Models.swift", r"^ +enableOfflineFallback: Bool = true$"
    )
    read_once(
        "ios/Sources/Controlvar/ExperimentationClient.swift",
        r"^ +self\.offlineStore = offlineStore \?\? OfflineStore\(\)$",
    )
    read_once(_KT, r"^ +private val offlineStore: OfflineStore = OfflineStore\(\)$")
    read_once(
        "android/sdk/src/main/kotlin/com/controlvar/android/OfflineStore.kt",
        r"^ +private val prefs: PrefsAdapter\? = null",
    )
    read_once("flutter/lib/src/models.dart", r"^ +this\.offlineFallback = true,$")
    read_once(
        "flutter/lib/src/client.dart",
        r"_offlineStore = offlineStore \?\? InMemoryOfflineStore\(\)",
    )
    read_once(
        "flutter/lib/src/shared_preferences_offline_store.dart",
        r"^class SharedPreferencesOfflineStore ",
    )


def test_a_php_cache_ttl_of_zero_never_expires():
    """The page: ``cacheTtl`` (300); 0 never expires. The config accepts 0."""
    read_once(
        "php/src/Cache.php",
        r"^ +\$expiresAt = \(\$effectiveTtl > 0\) \? microtime\(true\) \+ \$effectiveTtl : null;$",
    )
    read_once("php/src/SdkConfig.php", r"^ +if \(\$cacheTtl < 0\) \{$")


def test_a_restarted_react_native_app_gives_a_stored_answer_a_new_lifetime():
    """The page: up to 10 minutes. ``evaluateFlag`` copies an unexpired stored
    answer into memory, whose ``set`` gives it a whole ``cacheTtlMs`` and leaves
    the stored expiry alone: two lifetimes at most. When #2748 is fixed this
    fails, and the page's two sentences about a restart go."""
    read_once(
        "react-native/src/client.ts",
        r"^      const stored = this\.offlineFallback \? await this\.storage\.getFlag\(userId, flagKey\) : null;\n"
        r"      if \(stored && Date\.now\(\) <= stored\.expiresAt\) \{\n"
        r"        this\.flagCache\.set\(userId, flagKey, stored\.value\);$",
    )
    (pin,) = CACHE_DEFAULTS["react-native"]
    assert 2 * seconds(pin) == 10 * 60


# ---------------------------------------------------------------------------
# "Making it faster"
# ---------------------------------------------------------------------------
#: The cache lifetime the page's examples set, in seconds.
SHORT_LIFETIME = 5


@pytest.mark.parametrize("sdk", sorted(LOCAL))
def test_the_shortest_local_refresh_is_five_and_a_half_seconds(sdk):
    """The minimum interval at the top of the jitter."""
    jitter = read_once(*JITTER[sdk])
    high = (
        number(jitter, "low") + number(jitter, "span")
        if sdk == "js"
        else number(jitter, "high")
    )
    assert seconds(LOCAL[sdk]["minimum"]) * high == Fraction("5.5")


def test_the_shortest_time_through_a_relay_is_ten_and_a_half_seconds():
    """The relay's minimum interval at the top of its jitter, plus the SDK's
    5-second cache lifetime."""
    minimum = number(relay_read_once(RELAY["minimum"].path, RELAY["minimum"].pattern))
    high = number(relay_read_once(*RELAY_JITTER), "high")
    assert minimum * high + SHORT_LIFETIME == Fraction("10.5")


def test_a_five_second_lifetime_serves_500_users_an_address_and_asks_60_times_as_often():
    """6,000 requests a minute at one request per user every 5 seconds; and 5
    minutes over 5 seconds, the most the evaluations behind ``error_rate`` can
    multiply."""
    config = (REPO_ROOT / "backend" / "app" / "core" / "config.py").read_text("utf-8")
    limits = re.findall(r"^    SDK_RATE_LIMIT_PER_MINUTE: int = (\d+)$", config, re.M)
    assert len(limits) == 1
    assert Fraction(int(limits[0]), 60 // SHORT_LIFETIME) == 500
    assert Fraction(REMOTE_SECONDS, SHORT_LIFETIME) == 60


# ---------------------------------------------------------------------------
# The dashboard's rollback texts (#2747)
# ---------------------------------------------------------------------------
def dashboard(path: str) -> str:
    return (DASHBOARD / path).read_text(encoding="utf-8")


@pytest.mark.regression
def test_a_rollback_does_not_say_the_flag_is_already_off_for_every_user():
    """#2747: the success text said "is off for every user" while apps could
    still hold the old answer, and two notes promised "off at once"."""
    words = dashboard("utils/flagApprovals.ts")
    assert "is off for every user" not in words
    assert "flag off at once" not in words
    # Every text about a flag just turned off, or about to be, carries the note.
    assert re.search(
        r"^  return `\$\{name\} is off: the server answers off now\. \$\{APP_KEEPS_ANSWER_NOTE\} ",
        words,
        re.M,
    )
    assert re.search(
        r"^export const ROLL_BACK_REACH = `[^`]*\$\{APP_KEEPS_ANSWER_NOTE\}`;$",
        words,
        re.M,
    )
    assert re.search(
        r"^export const ROLL_BACK_EFFECT =\n  `[^`]*\$\{ROLL_BACK_REACH\}`;$",
        words,
        re.M,
    )
    assert re.search(
        r"^ +\{ROLL_BACK_REACH\}$", dashboard("pages/admin/safety.tsx"), re.M
    )
    assert re.search(
        r"^export const FLAG_OFF_CACHE_NOTE = `The server answers off now\. \$\{APP_KEEPS_ANSWER_NOTE\}`;$",
        dashboard("pages/feature-flags/[id].tsx"),
        re.M,
    )


@pytest.mark.regression
def test_the_dashboards_minutes_are_the_sdks_default_cache_lifetime():
    """The number in the dashboard's sentence is every SDK's own default but
    the edge SDK's, which is shorter ("usually")."""
    found = re.findall(
        r"^export const APP_KEEPS_ANSWER_NOTE =\n  '[^'\n]*for up to (\d+) minutes, and"
        r" longer on an open screen or an offline device\.';$",
        dashboard("utils/flagApprovals.ts"),
        re.M,
    )
    assert len(found) == 1, "the dashboard's note is gone or reads otherwise"
    lifetimes = {
        sdk: {seconds(pin) for pin in pins} for sdk, pins in CACHE_DEFAULTS.items()
    }
    stated = int(found[0]) * 60
    (edge,) = lifetimes.pop("edge")
    assert edge <= stated
    assert {sdk: life for sdk, life in lifetimes.items() if life != {stated}} == {}
