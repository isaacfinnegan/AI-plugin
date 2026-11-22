"""The denial a refused action reports, apart from any one authorization policy."""

from __future__ import annotations

DENIED_MESSAGE = (
    "[Action denied: the original Home Assistant user is not authorized for every target.]"
)


class ActionDenied(Exception):
    """An action was refused before anything was sent.

    ``message`` is what goes back to the model or the user. It never says why
    or who else exists: ``reason`` is for the log only.
    """

    def __init__(self, reason: str = "not authorized") -> None:
        super().__init__(DENIED_MESSAGE)
        self.reason = reason

    @property
    def message(self) -> str:
        return DENIED_MESSAGE
