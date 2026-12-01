# Optional reinforcement-learning task

## Environment

Install Gymnasium with `python -m pip install -e ".[rl]"`. Import
`ExecutionEnv` from `lob_lab.rl_env`. One episode asks an agent to execute a
fixed target quantity over a seeded sequence of synthetic top-of-book quotes.

The observation has six normalized or price-scaled values: remaining target
fraction, time remaining, quoted spread in basis points, displayed size
imbalance, latest midpoint return, and recent return volatility. The discrete
actions are wait, a small clip, a medium clip, or all remaining quantity.
Every action is capped by remaining quantity and displayed touch size.

Reward is negative signed implementation shortfall versus the episode's first
midpoint, including fees. At the horizon, unfilled quantity is marked to the
final midpoint and receives an additional unfilled penalty. The environment
does not reward merely holding inventory or mark-to-market speculation. Cost
parameters are explicit constructor settings.

`TWAPExecutionBaseline` is a deterministic non-RL comparison. It emits spaced
clips and an urgent terminal action. Optional PPO training is available in
`scripts/train_ppo.py` after installing `python -m pip install -e ".[rl-train]"`.

## Limits and evaluation

The task uses synthetic price paths, a single displayed touch, no passive
queue, and a short observation vector. These simplifications make it suitable
for learning Gymnasium interfaces, not for validating a trading policy.
Policies can overfit the generator, reward scaling, or random seeds. Compare
multiple seeds against TWAP, preserve untouched evaluation seeds, and report
all fees and penalties. A PPO result is not evidence of profitability.
