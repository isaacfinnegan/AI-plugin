# Real Home Assistant contract tests

Run this suite in a separate Python process from `tests/`: the latter injects
Home Assistant stubs during collection. The verified local matrix is:

| Home Assistant | Python | Requirements | Local result |
| --- | --- | --- | --- |
| 2025.7.4 | 3.13 | `requirements-2025.7.4.txt` | 22 passed, 1 skipped |
| 2026.2.3 | 3.13 | `requirements-2026.2.3.txt` | 22 passed, 1 skipped |
| 2026.11.2 (target) | 3.14 | `requirements.txt` | 23 passed |

The intermediate is the last 2026.2 patch, immediately before the 2026.3
switch to Python 3.14. Local runs were on macOS; CI runs these same cells on
Linux. These are sampled releases, not proof for every version between them,
and the manifest's 2025.7.0 minimum itself was not tested.

For the target:

```sh
python3.14 -m venv .venv-real-ha
. .venv-real-ha/bin/activate
pip install -r real_ha_tests/requirements.txt
python -m pytest -q real_ha_tests
```

For an older cell use a fresh Python 3.13 environment, install its requirements
file, and set `REAL_HA_EXPECTED_VERSION` to its exact version, for example:

```sh
python3.13 -m venv .venv-real-ha-2025
. .venv-real-ha-2025/bin/activate
pip install -r real_ha_tests/requirements-2025.7.4.txt
REAL_HA_EXPECTED_VERSION=2025.7.4 python -m pytest -q real_ha_tests
```

The version assertion defaults to 2026.11.2; an incorrect or missing override
fails rather than silently testing a different core. The older cores expose
Assist tools without the `intent__` namespace; tests discover the exact
available name before checking authorization and effects. Their admin-only
built-in `homeassistant` LLM API does not exist, so the corresponding test is
explicitly skipped; all other tests still run. The harness disables HA runtime
pip installation, so component dependencies are installed explicitly.
2025.7's aiodns requires `pycares<5` despite an open dependency. In addition,
HA 2025.7's separate built-in MCP integration pins MCP 1.5.0, which lacks the
streamable HTTP module required by this plugin; the test environment uses MCP
1.26.0 and does not validate coexistence with that built-in integration. The
2026.2 AI Task import requires camera's PyTurboJPEG package even without the
camera integration being set up.

Tool-source tests build the source with an explicit active Assist policy, as the
entry-owned policy fails closed without one.

The suite checks real-core imports, authorization, diagnostics and lifecycle
contracts, including config-entry setup/reload/unload and injected partial
platform forwarding. One failure-path test mocks platform unload; the reload
and rollback tests use real HA platform unloading. External model services are
not exercised. CI also runs the frontend's Node fake-DOM tests, which are not a
real-browser test. Installing missing component dependencies does not mean all
optional integrations or production configurations have been tested.
