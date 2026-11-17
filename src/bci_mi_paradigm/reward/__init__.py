"""Reward subsystem — two independent modules.

``policy``  *when* to reward: ``per_hit`` (default), ``ratio`` (FR-n), ``none``.
``sink``    *how* to reward: ``serial`` (default, Arduino), ``test`` (dry run),
            ``off``.

They share no code: ``policy`` only produces a decision, ``sink`` only sends
one, so either side can be replaced without touching the other.  They are
combined in exactly one place, ``bci_mi_paradigm.paradigms.web_grid.runner`` /
``reporting``.  Import the modules directly::

    from bci_mi_paradigm.reward.policy import build_reward_policy
    from bci_mi_paradigm.reward.sink import build_reward_sink
"""
