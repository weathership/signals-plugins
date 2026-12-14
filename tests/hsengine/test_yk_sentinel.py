"""Agent-rtc queue names and protocol GPU packing — no Kubernetes client."""
from __future__ import annotations

import os

import pytest

from hsengine.engine import federation, yk_sentinel as yk


def test_agent_rtc_queue_uses_the_requested_leaf():
    assert yk.QUEUE == "root.internal.inference.agent-rtc"
    assert yk.RESOURCE_CLASS == "internal.inference.agent-rtc"
    assert yk.WORKLOAD_ID == "hermes-agent-rtc"
    assert yk.CEREBRAS_QUEUE == "root.external.token-metered"
    assert yk.COMPUTE_QUEUE == "root.internal.compute"
    assert yk.GPU_TOKENS == 1
    claims = yk.interactive_yk_claims()
    assert claims[:3] == [
        (yk.QUEUE, 1),
        (yk.CEREBRAS_QUEUE, 0),
        (yk.COMPUTE_QUEUE, 0),
    ]
    assert claims[-1] == ("root.internal.inference.heavy", 4)
    assert sum(gpu for _, gpu in claims) == 5


def test_pick_agent_rtc_gpu_is_the_high_end_token():
    assert yk.pick_agent_rtc_gpu(set(), 6) == 5
    assert yk.pick_agent_rtc_gpu({0, 1, 2, 3}, 6) == 5
    assert yk.pick_agent_rtc_gpu({0, 1, 2, 3, 5}, 6) == 4


def test_pick_agent_rtc_gpu_denies_when_all_pinned():
    with pytest.raises(RuntimeError, match="no free GPU"):
        yk.pick_agent_rtc_gpu({0, 1, 2, 3, 4, 5}, 6)


def test_moshi_supervisor_require_runtime_deps_names_uv_add(monkeypatch):
    import builtins

    from hsengine.engine.moshi_supervisor import require_runtime_deps

    real = builtins.__import__

    def boom(name, *args, **kwargs):
        if name == "grpc":
            raise ModuleNotFoundError("No module named 'grpc'")
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", boom)
    with pytest.raises(RuntimeError, match="uv add --optional signals"):
        require_runtime_deps()


def test_yk_sentinel_has_no_kubernetes_client():
    for name in (
        "apply_manifest",
        "apply_sentinel",
        "apply_cerebras_thinking",
        "wait_admitted",
        "delete_sentinel",
        "_kubectl",
        "application_yaml",
        "cerebras_thinking_yaml",
        "admit",
        "release",
        "parse_gpu_rows",
    ):
        assert not hasattr(yk, name), name


def test_lease_one_gpu_takes_the_agent_rtc_slot(tmp_path, monkeypatch):
    monkeypatch.setattr(yk, "LEASE_DIR", tmp_path)
    monkeypatch.setattr(
        "hsengine.engine.federation.peer_gpu_occupancy",
        lambda: (frozenset({0, 1, 2, 3}), 6),
    )
    idx = yk.lease_one_gpu(os.getpid())
    assert idx == 5
    assert yk.our_gpu_ids() == [5]


def test_assert_interpreter_live_denies_missing_pt_interp(tmp_path, monkeypatch):
    from hsengine.engine import moshi_supervisor as ms

    fake = tmp_path / "moshi-server"
    fake.write_bytes(b"\x7fELF")
    monkeypatch.setattr(
        ms, "_elf_interpreter", lambda _p: "/nix/store/gone/ld-linux-x86-64.so.2"
    )
    with pytest.raises(RuntimeError, match="rebuild-moshi-server"):
        ms.assert_interpreter_live(fake)


def test_moshi_ld_path_includes_cuda():
    from hsengine.engine.moshi_supervisor import _ld_library_path

    path = _ld_library_path(None)
    assert "/usr/local/cuda/lib64" in path
    assert "nvidia-libs" in path


def test_stt_config_is_the_packaged_toml(tmp_path, monkeypatch):
    from hsengine.engine import moshi_supervisor as ms

    monkeypatch.delenv("MOSHI_STT_CONFIG", raising=False)
    path = ms.stt_config_path()
    assert path.is_file()
    assert path.name == "stt-1b.toml"
    assert "hsengine" in str(path)
    override = tmp_path / "custom.toml"
    override.write_text("static_dir = './static/'\n")
    monkeypatch.setenv("MOSHI_STT_CONFIG", str(override))
    assert ms.stt_config_path() == override


def test_devenv_root_prefers_env_not_package_file(tmp_path, monkeypatch):
    from hsengine.engine import moshi_supervisor as ms

    monkeypatch.setenv("DEVENV_ROOT", str(tmp_path))
    assert ms.devenv_root() == tmp_path
    monkeypatch.delenv("DEVENV_ROOT", raising=False)
    monkeypatch.setenv("HERMES_ROOT", str(tmp_path / "hermes"))
    assert ms.devenv_root() == tmp_path / "hermes"
