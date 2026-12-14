"""Find HermesEngine stubs for the process that serves the Webapp.

``hermes webapp`` and Hermes Desktop mount ``dashboard/plugin_api.py`` inside
the gateway. That interpreter is not the devenv dashboard, and a stock
install does not put this checkout on ``sys.path``. Stubs are taken from an
installed ``signals-hsengine`` package, from ``SIGNALS_PLUGINS``, or from the
checkout that contains this plugin (``scripts/install.sh`` symlinks).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_MISSING = (
    "HermesEngine stubs are not importable in the process that serves the Webapp. "
    "Install signals-hsengine into that interpreter "
    "(./scripts/install.sh --engine from this checkout), or set SIGNALS_PLUGINS "
    "to the checkout. The engine sidecar stays a separate process."
)


def signals_plugins_root() -> Path | None:
    """Checkout that contains ``hsengine/``, if one is visible from here."""
    env = (os.environ.get("SIGNALS_PLUGINS") or "").strip()
    if env:
        root = Path(env).expanduser()
        if (root / "hsengine" / "__init__.py").is_file():
            return root
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "hsengine" / "__init__.py").is_file() and (parent / "plugins").is_dir():
            return parent
    return None


def import_engine_stubs():
    """``(hermes_engine_pb2, hermes_engine_pb2_grpc)`` or ImportError with the install hint."""
    try:
        from hsengine.engine.generated import hermes_engine_pb2 as pb
        from hsengine.engine.generated import hermes_engine_pb2_grpc as pb_grpc
    except ImportError:
        root = signals_plugins_root()
        if root is None:
            raise ImportError(_MISSING) from None
        root_s = str(root)
        if root_s not in sys.path:
            sys.path.insert(0, root_s)
        try:
            from hsengine.engine.generated import hermes_engine_pb2 as pb
            from hsengine.engine.generated import hermes_engine_pb2_grpc as pb_grpc
        except ImportError as exc:
            raise ImportError(_MISSING) from exc
    return pb, pb_grpc


def import_grpc():
    """The ``grpc`` module, or ImportError naming the gateway interpreter."""
    try:
        import grpc
    except ImportError as exc:
        raise ImportError(
            "grpc is not installed in the interpreter that serves the Webapp. "
            "Install signals-hsengine into that environment "
            "(it depends on grpcio). The engine sidecar is unchanged."
        ) from exc
    return grpc
