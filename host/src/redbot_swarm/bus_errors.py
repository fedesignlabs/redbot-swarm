class BusUnavailableError(ConnectionError):
    """No server answered a bus request."""


class BusRejectedError(Exception):
    """The server rejected a bus request or sent an invalid reply."""
