import logging
import os

from synapse.knowledge.app import create_app
from synapse.serving import serve


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    # loopback by default; a container sets KNOWLEDGE_HOST and publishes no port
    serve(create_app(), host=os.environ.get("KNOWLEDGE_HOST", "127.0.0.1"), port=int(os.environ.get("KNOWLEDGE_PORT", "8802")))


if __name__ == "__main__":
    main()
