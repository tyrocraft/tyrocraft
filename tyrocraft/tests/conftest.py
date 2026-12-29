"""Set-up for every test."""

import functools
import os
import tempfile

from tyrocraft.application import access

# Tests must not find or change the keys and tokens of whoever runs them
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="tyrocraft-tests-")
os.environ.pop("TYROCRAFT_STORE_KEY", None)
# Many tests with several users are about something else than what kind of project it is
access.FILE_PROJECT_USERS = 1000

try:
    from starlette.testclient import TestClient
except ImportError:  # without the studio extra its tests are skipped
    pass
else:
    from tyrocraft.studio import create_app

    # Most tests are about something else than who may do it: those about the login ask for it.
    # Studios that a test starts with the command line do ask
    assert create_app.__kwdefaults__["login"] is True
    create_app.__kwdefaults__["login"] = False

    # Requests come from this machine under a name it has, as a person's browser sends them:
    # the Studio refuses starlette's "http://testserver" (interfaces/guard.py)
    TestClient.__init__ = functools.partialmethod(  # type: ignore[assignment,method-assign]
        TestClient.__init__, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    )
