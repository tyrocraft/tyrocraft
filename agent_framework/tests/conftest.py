"""Set-up for every test."""

import functools

try:
    from starlette.testclient import TestClient
except ImportError:  # without the studio extra its tests are skipped
    pass
else:
    # Requests come from this machine under a name it has, as a person's browser sends them:
    # the Studio refuses starlette's "http://testserver" (interfaces/guard.py)
    TestClient.__init__ = functools.partialmethod(  # type: ignore[assignment,method-assign]
        TestClient.__init__, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)
    )
