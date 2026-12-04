"""Shared Compass model defaults.

Kept dependency-light so CLIs, tests and evaluation harnesses can import the default without
importing the Compass engine or any model provider backends.
"""

DEFAULT_COMPASS_MODEL = "anthropic:claude-sonnet-5-5"
