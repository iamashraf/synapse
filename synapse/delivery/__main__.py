import os

from synapse.logsetup import configure_logging
from synapse.providers.secrets import check_secret_env
from synapse.serving import serve
from synapse.delivery.app import create_app


def main() -> None:
    configure_logging()
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    # loopback by default; a container sets DELIVERY_HOST and publishes no port
    serve(create_app(os.environ.get("DELIVERY_DB", "delivery.db")), host=os.environ.get("DELIVERY_HOST", "127.0.0.1"),
          port=int(os.environ.get("DELIVERY_PORT", "8821")))


if __name__ == "__main__":
    main()
