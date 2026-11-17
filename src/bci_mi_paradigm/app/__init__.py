"""Application composition: CLI, configuration parsing, logging and runner.

This is the composition root: it may depend on every shared layer and on the
paradigm registry, but never on a concrete paradigm module.
"""
