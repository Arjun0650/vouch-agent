"""Domain errors for the dashboard API."""


class DatasetNotFoundError(LookupError):
    """Raised when a dataset id does not exist."""
