"""No address of the internet is looked up: for the test server and, through ``sitecustomize.py``, for every Python
process that it starts."""

import socket


def stay_at_home() -> None:
    """As in tests/conftest.py. Playtest had fetched the real card back."""
    look_up = socket.getaddrinfo

    def only_here(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name and name != "localhost" and not name.replace(".", "").isdigit() and ":" not in name:
            raise socket.gaierror(f"The test server asked for {name}. It has no internet: give it a stand-in.")
        return look_up(host, *args, **kwargs)

    socket.getaddrinfo = only_here
