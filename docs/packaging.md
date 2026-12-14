# Packaging

The canonical install clones from GitHub into `$HERMES_HOME/plugins/<name>/`:

```bash
hermes plugins install weathership/signals-plugins/plugins/signals-oip
```

- `scripts/install-from-github.sh` runs that for all four plugins.
- Hermes accepts `owner/repo/subdir` (and `#subdir` on a full Git URL).
- `scripts/install.sh` is the developer path: symlink a local checkout
  into the active profile (`HERMES_HOME` or
  `~/.hermes/profiles/$HERMES_PROFILE`). It is not the published install.
- This repository is not a pip package. Hermes discovers plugins by finding
  `plugin.yaml` and `__init__.py` on its plugin search path.

These plugins live in this repository so they can integrate a Hermes
profile with a Signals federated workspace. Signals memory is provided
here rather than by Hermes's bundled `plugins/memory/`.

The lattice engine (`hsengine`) is packaged here as **`signals-hsengine`**
(`pip install -e .` from this checkout, or `uv pip install -e`). It is
not a Hermes plugin kind: it is a sidecar process (`hermes-engine` /
`python -m hsengine`) that Listen's `plugin_api` talks to over gRPC.
`scripts/install.sh` installs both the plugin symlinks and that extra.

Hermes itself should stay stock plus generic seams (session runtime
overlay entry point `hermes_agent.session_runtime`, dashboard
`tab.position`, desktop `desktop/plugin.js`). AgentRTC-specific code
does not belong in hermes-agent.

## Webapp and Desktop

New Hermes installs serve the gateway Webapp (`hermes webapp`) and Hermes
Desktop. Those shells do not load dashboard tabs. A plugin that has a page
ships `desktop/plugin.js` beside `dashboard/plugin_api.py`. The gateway
copies that half into `desktop-plugins/<name>/` and the page calls
`ctx.rest`, which hits the same `/api/plugins/<name>/` router.

`signals-listen` and `signals-wiki` ship that half (`/listen`, `/wiki`).
Enable each one under Capabilities → Plugins. The Python half still has to
be in `plugins.enabled`, or `ctx.rest` has no backend.

The Listen offer runs inside the gateway process, not the engine. That
interpreter needs `grpc` and the HermesEngine stubs
(`./scripts/install.sh --engine`, or `SIGNALS_PLUGINS` pointing at this
checkout). The engine sidecar (`python -m hsengine`) stays a separate
process. Microphone capture needs a secure context: HTTPS, or
`127.0.0.1`. The dashboard tab remains for a process that still runs
`hermes dashboard`.

Going forward, that workspace requires
[impala_fdw](https://github.com/weathership/impala_fdw) on Signals
Postgres so Impala's transparent hierarchical storage (Kudu hot, Iceberg
cold, unified SQL views) is available as foreign tables. Certain local
plugin functions may assume those tables exist. The README Impala FDW
section describes that requirement.
