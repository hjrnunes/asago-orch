"""Opt-in line coverage of the component code that real runs execute.

``capture`` wraps the producer and consumer subprocess stages;
``report`` combines the data of several runs. ``worker.py`` is the script both
steps run inside a component's own interpreter. Import the submodules
directly; this package imports nothing so that the runner can depend on
``capture`` without a cycle.
"""
