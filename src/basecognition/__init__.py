"""BaseCognition Core: independent verification infrastructure for autonomous systems.

AI executes. BaseCognition verifies.
"""

from typing import Any

from basecognition._version import RUNTIME_VERSION, __version__

__all__ = ["RUNTIME_VERSION", "BaseCognition", "__version__"]


def __getattr__(name: str) -> Any:
    if name == "BaseCognition":
        from basecognition.sdk.client import BaseCognition

        return BaseCognition
    raise AttributeError(name)
