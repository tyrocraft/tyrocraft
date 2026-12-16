"""The :class:`Client` protocol; :class:`LocalClient` runs the use cases in-process,
:class:`HttpClient` calls a running Studio's REST API."""

from agent_framework.interfaces.client.http import HttpClient
from agent_framework.interfaces.client.local import LocalClient
from agent_framework.interfaces.client.protocol import Client, Record

__all__ = ["Client", "HttpClient", "LocalClient", "Record"]
