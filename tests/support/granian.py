"""
---------------
- granian.py -
---------------

A stand-in for Granian shared by the serve and proxy tests: remembers how it was made and what
it was told to serve.
"""

# System Imports
from collections.abc import Callable
from typing import Any, ClassVar


class FakeGranian:
    made: ClassVar[list[FakeGranian]] = []

    def __init__(self, target: str, **options: Any) -> None:
        self.target = target
        self.options = options
        self.loader: Callable[[], Any] | None = None
        self.wrap_loader: bool | None = None
        FakeGranian.made.append(self)

    def serve(self, *, target_loader: Callable[[], Any], wrap_loader: bool = True) -> None:
        self.loader = target_loader
        self.wrap_loader = wrap_loader
