"""Errors raised while building the code graph."""


class GraphError(Exception):
    """Base class for code-graph errors."""


class MissingExtraError(GraphError):
    """Reading the graph needs an optional dependency that isn't installed."""


class UnreadableIndexError(GraphError):
    """A code index exists but can't be read: unreadable, not the expected format, or empty."""
