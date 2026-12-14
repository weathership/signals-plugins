#!/usr/bin/env bash
# Install Signals Hermes plugins into the active HERMES_HOME.
#
# Symlinks each plugins/<name>/ directory to $HERMES_HOME/plugins/<name>/.
# Does not clone into the runtime path — the checkout stays the source of truth.
#
#   ./scripts/install.sh
#   ./scripts/install.sh --quiet
#   ./scripts/install.sh --engine   # also pip install -e this checkout (hsengine sidecar)
#   HERMES_PROFILE=coder ./scripts/install.sh
set -euo pipefail

QUIET=0
UNINSTALL=0
INSTALL_ENGINE=0
for arg in "$@"; do
  case "$arg" in
    --quiet|-q) QUIET=1 ;;
    --engine) INSTALL_ENGINE=1 ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help)
      sed -n '2,16p' "$0"
      exit 0
      ;;
    *)
      echo "unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

say() { [[ "$QUIET" -eq 1 ]] || printf '%s\n' "$*"; }
die() { printf 'DENY: %s\n' "$*" >&2; exit 1; }

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGINS_SRC="$REPO_ROOT/plugins"

if [[ -n "${HERMES_PROFILE:-}" ]]; then
  HOME_ROOT="${HERMES_HOME:-$HOME/.hermes}"
  # Profile homes are ~/.hermes/profiles/<name>, not nested under an already-overridden HERMES_HOME.
  TARGET_ROOT="$HOME/.hermes/profiles/${HERMES_PROFILE}"
else
  TARGET_ROOT="${HERMES_HOME:-$HOME/.hermes}"
fi

PLUGIN_ROOT="$TARGET_ROOT/plugins"
SKILL_ROOT="$TARGET_ROOT/skills/note-taking"
ZETTEL_SKILL_DEST="$SKILL_ROOT/zettel"
PLUGINS=(signals-oip signals-memory signals-compact signals-listen signals-zettel signals-holoviews)

preflight_link() {
  local dest="$1" src="$2"
  if [[ -L "$dest" ]]; then
    local current
    current="$(readlink -f "$dest" 2>/dev/null || readlink "$dest")"
    local want
    want="$(readlink -f "$src" 2>/dev/null || echo "$src")"
    if [[ "$current" == "$want" ]]; then
      return 0
    fi
    die "$dest is a symlink to $current (expected $want). Remove it or pass --uninstall."
  fi
  if [[ -e "$dest" ]]; then
    say "skip $(basename "$dest") (already at $dest; not our symlink)"
    return 2
  fi
}

if [[ "$UNINSTALL" -eq 1 ]]; then
  for name in "${PLUGINS[@]}"; do
    dest="$PLUGIN_ROOT/$name"
    if [[ -L "$dest" ]]; then
      rm "$dest"
      say "removed $dest"
    elif [[ -e "$dest" ]]; then
      die "$dest exists and is not a symlink; not removing."
    fi
  done
  if [[ -L "$ZETTEL_SKILL_DEST" ]]; then
    rm "$ZETTEL_SKILL_DEST"
    say "removed $ZETTEL_SKILL_DEST"
  fi
  say "uninstalled Signals plugins from $PLUGIN_ROOT"
  exit 0
fi

[[ -d "$PLUGINS_SRC" ]] || die "missing $PLUGINS_SRC"
mkdir -p "$PLUGIN_ROOT"

for name in "${PLUGINS[@]}"; do
  src="$PLUGINS_SRC/$name"
  dest="$PLUGIN_ROOT/$name"
  [[ -d "$src" && -f "$src/plugin.yaml" ]] || die "missing plugin $src"
  st=0
  preflight_link "$dest" "$src" && st=0 || st=$?
  if [[ $st -eq 2 ]]; then
    continue
  elif [[ $st -ne 0 ]]; then
    exit "$st"
  fi
  if [[ ! -e "$dest" && ! -L "$dest" ]]; then
    ln -s "$src" "$dest"
  fi
  say "linked $dest -> $src"
done

# Dashboard Skills page scans $HERMES_HOME/skills, not plugin register_skill.
mkdir -p "$SKILL_ROOT"
zettel_src="$PLUGINS_SRC/signals-zettel/skills/zettel"
if [[ -d "$zettel_src" ]]; then
  st=0
  preflight_link "$ZETTEL_SKILL_DEST" "$zettel_src" && st=0 || st=$?
  if [[ $st -eq 0 && ! -e "$ZETTEL_SKILL_DEST" && ! -L "$ZETTEL_SKILL_DEST" ]]; then
    ln -s "$zettel_src" "$ZETTEL_SKILL_DEST"
  fi
  [[ $st -eq 2 ]] || say "linked $ZETTEL_SKILL_DEST -> $zettel_src"
fi

say ""
if [[ "$INSTALL_ENGINE" -eq 1 ]]; then
  # Sidecar engine (AgentRTC, lattice gRPC). Not a Hermes plugin kind —
  # it is a Python package so `python -m hsengine` / `hermes-engine` work.
  if command -v uv >/dev/null 2>&1; then
    say "installing signals-hsengine (editable) into the active venv"
    uv pip install -e "$REPO_ROOT"
  elif command -v pip >/dev/null 2>&1; then
    say "installing signals-hsengine (editable) with pip"
    pip install -e "$REPO_ROOT"
  else
    die "no uv/pip on PATH; cannot install signals-hsengine"
  fi
fi

say "Installed Signals plugins at $PLUGIN_ROOT"
say "Activate in config.yaml:"
say ""
say "  plugins:"
say "    enabled:"
say "      - signals-oip"
say "      - signals-memory"
say "      - signals-compact"
say "      - signals-listen"
say "      - signals-zettel"
say "      - signals-holoviews"
say "  model:"
say "    provider: signals"
say "    model: thinking"
say "  memory:"
say "    provider: signals-memory"
say "  context:"
say "    engine: signals"
say ""
say "Webapp and Desktop load desktop/plugin.js (Listen at /listen, Wiki at /wiki)."
say "Enable those pages under Capabilities → Plugins. plugins.enabled still"
say "gates the Python API. The gateway interpreter needs signals-hsengine"
say "(./scripts/install.sh --engine). The engine sidecar stays separate."
say ""
say "Published install (GitHub, not this checkout):"
say "  hermes plugins install weathership/signals-plugins/plugins/signals-oip"
say "  ./scripts/install-from-github.sh --enable"
say "Restart Hermes after enabling."
