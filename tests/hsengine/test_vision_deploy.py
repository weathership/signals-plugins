"""AgentRTC asks Signals for a non-FP4 Inkling on the heavy GPUs."""
from __future__ import annotations

import pytest

from hsengine.engine import vision_deploy as vd
from hsengine.engine.coordination import interactive_postures
from hsengine.engine.yk_sentinel import interactive_yk_claims


def test_bf16_needs_four_cards_and_fp8_needs_two() -> None:
    assert vd.tensor_parallel("bf16") == 4
    assert vd.tensor_parallel("fp8") == 2


def test_nvfp4_is_refused() -> None:
    with pytest.raises(ValueError, match="non-FP4"):
        vd.tensor_parallel("nvfp4")


def test_default_activity_claims_heavy_and_orders_the_swap() -> None:
    assert interactive_yk_claims()[-1] == ("root.internal.inference.heavy", 4)
    postures = interactive_postures()
    assert postures["gaius.endpoint.thinking"] == "yield"
    assert postures["gaius.endpoint.vision"] == "deploy"
    assert postures["gaius.vision.precision"] == "bf16"
    assert postures["gaius.vision.tensor_parallel"] == "4"
    assert postures["gaius.vision.model"] == vd.MODEL
    assert "nvfp4" not in postures["gaius.vision.precision"]
