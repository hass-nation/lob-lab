"""Optional Gymnasium environment tests (skipped without the RL extra)."""

import numpy as np
import pytest

gym = pytest.importorskip("gymnasium")

# Imported after the importorskip so the module loads only when gymnasium exists.
from lob_lab.rl_env import ExecutionEnv, TWAPExecutionBaseline  # noqa: E402


def test_environment_observation_action_spaces_and_reset_seed():
    env = ExecutionEnv(steps=10, seed=12)
    first, first_info = env.reset(seed=12)
    second, second_info = env.reset(seed=12)
    assert env.observation_space.contains(first)
    assert env.action_space.contains(0)
    assert np.array_equal(first, second)
    assert first_info["benchmark_midprice"] == second_info["benchmark_midprice"]


def test_environment_step_returns_gymnasium_five_tuple():
    env = ExecutionEnv(steps=5, seed=2)
    observation, _ = env.reset(seed=2)
    next_obs, reward, terminated, truncated, info = env.step(1)
    assert env.observation_space.contains(next_obs)
    assert isinstance(reward, float)
    assert isinstance(terminated, bool)
    assert truncated is False
    assert "remaining_quantity" in info


def test_execution_is_capped_by_displayed_touch_size():
    env = ExecutionEnv(target_quantity=100, steps=2, seed=3, fee_bps=0, slippage_bps=0)
    env.reset(seed=3)
    _, _, _, _, info = env.step(3)
    assert 0 <= info["filled_this_step"] <= 10
    assert info["remaining_quantity"] >= 90


def test_unfilled_quantity_receives_terminal_penalty():
    env = ExecutionEnv(target_quantity=10, steps=2, seed=1, unfilled_penalty_bps=25)
    env.reset(seed=1)
    _, _, _, _, _ = env.step(0)
    _, reward, terminated, _, info = env.step(0)
    assert terminated
    assert info["remaining_quantity"] == 10
    assert info["terminal_cost"] > 0
    assert reward < 0


def test_completed_episode_masks_quantity_actions_and_requires_reset():
    env = ExecutionEnv(target_quantity=1, steps=2, seed=5, fee_bps=0, slippage_bps=0)
    env.reset(seed=5)
    env.step(3)
    # Finish any residual using the only final quote.
    if env._remaining > 0:
        env.step(3)
    assert env._remaining == 0
    assert env.action_masks().tolist() == [True, False, False, False]
    with pytest.raises(RuntimeError, match="reset"):
        env.step(0)


def test_twap_non_rl_baseline_returns_valid_discrete_actions():
    env = ExecutionEnv(steps=12, seed=8)
    baseline = TWAPExecutionBaseline(steps=12)
    observation, _ = env.reset(seed=8)
    actions = []
    terminated = False
    while not terminated:
        action = baseline.action(observation)
        assert env.action_space.contains(action)
        observation, _, terminated, _, _ = env.step(action)
        actions.append(action)
    assert 2 in actions
    assert actions[-1] == 3


def test_gymnasium_environment_checker():
    from gymnasium.utils.env_checker import check_env

    check_env(ExecutionEnv(steps=8), skip_render_check=True)
