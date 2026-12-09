"""Source-specific data readers; experiment execution stays in the shared runner."""

from . import mpbench

REGISTRY = {'mpbench': mpbench}
