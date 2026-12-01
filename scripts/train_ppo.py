"""Optional Stable-Baselines3 PPO example for the simplified execution task."""

from __future__ import annotations

import argparse

from stable_baselines3 import PPO

from lob_lab.rl_env import ExecutionEnv


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timesteps", type=int, default=20_000)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--output", default="models/lob_lab_ppo")
    args = parser.parse_args()
    env = ExecutionEnv(seed=args.seed)
    model = PPO("MlpPolicy", env, seed=args.seed, verbose=1, n_steps=256, batch_size=64)
    model.learn(total_timesteps=args.timesteps)
    model.save(args.output)
    print(f"saved PPO policy to {args.output}.zip")


if __name__ == "__main__":
    main()
