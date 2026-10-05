"""Shared pytest setup.

This file must exist: pytest's rootdir-based import mode puts ``tests/`` on
``sys.path`` because of it, which lets the test modules import the shared
builders (``artifact_package_builder``, ``run_record_builder``).
"""
