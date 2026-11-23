"""Reward subsystem.

Three roles, deliberately separate:

``policy``  *when* to reward: ``per_hit`` (default), ``ratio`` (FR-n),
            ``none``.  Returns a ``RewardDecision``; no hardware access.
``sink``    *how* to reward: backends for ``serial`` (Arduino), ``test``
            (dry run) and ``off``.  Owns the physical unit, range, encoding and
            transport.
``system``  the session-scoped facade: composes policy and backend, owns
            counters, polls asynchronous ``queued -> dispatched/error/dropped``
            reports, and forwards records to journal callbacks.

Import the pieces directly::

    from bci_mi_paradigm.reward.policy import build_reward_policy
    from bci_mi_paradigm.reward.sink import build_reward_backend
    from bci_mi_paradigm.reward.system import RewardSystem
"""
