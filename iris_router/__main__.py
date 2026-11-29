"""Start iris: `python -m iris_router`. Settings come from the environment (see the README)."""

import logging
import os

import uvicorn

from .app import Settings, create_app

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings = Settings.from_environment()
    # With no identity provider there is no way to tell callers apart, so iris listens on this machine only.
    host = "0.0.0.0" if settings.issuer else "127.0.0.1"  # noqa: S104  # nosec B104 - only with sign-in switched on
    if not settings.issuer:
        logging.getLogger("iris").warning("IRIS_ISSUER is not set: answering this machine only, with no sign-in")
    uvicorn.run(create_app(settings=settings), host=host, port=int(os.environ.get("IRIS_PORT", "8080")), proxy_headers=False)
