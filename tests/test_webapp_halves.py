"""Webapp and Desktop load desktop/plugin.js, not the dashboard tab bundle."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
LISTEN = REPO / "plugins" / "signals-listen"
WIKI = REPO / "plugins" / "signals-wiki"
ALLOWED_IMPORTS = {"@hermes/plugin-sdk", "react", "react/jsx-runtime"}


def _load_engine_client(path: Path):
    spec = importlib.util.spec_from_file_location(f"engine_client_{path.parent.name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _import_specifiers(source: str) -> set[str]:
    found = set()
    for line in source.splitlines():
        stripped = line.strip()
        if not stripped.startswith("import "):
            continue
        if " from " in stripped:
            found.add(stripped.split(" from ", 1)[1].strip().strip("'\"").rstrip(";"))
        elif stripped.startswith("import '") or stripped.startswith('import "'):
            found.add(stripped.split(None, 1)[1].strip().strip("'\"").rstrip(";"))
    return found


@pytest.mark.parametrize("plugin", [LISTEN, WIKI])
def test_desktop_half_is_plain_esm(plugin: Path):
    path = plugin / "desktop" / "plugin.js"
    source = path.read_text(encoding="utf-8")
    assert f"id: '{plugin.name}'" in source
    assert "ROUTES_AREA" in source
    assert "SIDEBAR_NAV_AREA" in source
    assert "ctx.rest(" in source
    assert "<div" not in source
    assert _import_specifiers(source) <= ALLOWED_IMPORTS
    node = shutil.which("node")
    if node:
        subprocess.run([node, "--check", str(path)], check=True)


def test_listen_offer_waits_for_engine_sdp():
    source = (LISTEN / "desktop" / "plugin.js").read_text(encoding="utf-8")
    assert "OFFER_TIMEOUT_MS = 300000" in source
    assert "path: '/listen'" in source


def test_checkout_root_resolves_from_the_plugin():
    mod = _load_engine_client(LISTEN / "engine_client.py")
    assert mod.signals_plugins_root() == REPO


def test_missing_checkout_names_the_gateway_install(tmp_path, monkeypatch):
    copied = tmp_path / "loose" / "engine_client.py"
    copied.parent.mkdir()
    shutil.copy(LISTEN / "engine_client.py", copied)
    monkeypatch.delenv("SIGNALS_PLUGINS", raising=False)
    mod = _load_engine_client(copied)
    assert mod.signals_plugins_root() is None
    assert "install.sh --engine" in mod._MISSING
    assert "Webapp" in mod._MISSING


def test_signals_plugins_env_wins(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    (root / "hsengine").mkdir(parents=True)
    (root / "hsengine" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("SIGNALS_PLUGINS", str(root))
    mod = _load_engine_client(LISTEN / "engine_client.py")
    assert mod.signals_plugins_root() == root


def test_installed_or_checkout_stubs_expose_webrtc_offer():
    mod = _load_engine_client(LISTEN / "engine_client.py")
    try:
        pb, pb_grpc = mod.import_engine_stubs()
    except ImportError as exc:
        if "grpc" in str(exc).lower() or "HermesEngine stubs" in str(exc):
            pytest.skip(str(exc))
        raise
    assert hasattr(pb, "WebRtcOfferRequest")
    assert hasattr(pb_grpc, "HermesEngineStub")
