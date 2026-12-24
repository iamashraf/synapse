import os
import sys

from synapse.knowledge import domain_pack
from synapse.knowledge import result as gate
from synapse.knowledge.answerlog import AnswerLog, db_path
from synapse.knowledge.app import create_app
from synapse.knowledge.doc_routes import store_dirs
from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground import purge_clients
from synapse.knowledge.ground.router import from_file
from synapse.knowledge.sync.engine import SyncEngine
from synapse.knowledge.sync.purge import PurgeEngine
from synapse.logsetup import configure_logging
from synapse.providers.secrets import ConfigError, check_secret_env
from synapse.serving import serve
from synapse.tls import policies, switch
from synapse.tls.asgi import Listener
from synapse.tls.asgi import serve as serve_tls


def _address(env=os.environ) -> tuple[str, int]:
    return env.get("KNOWLEDGE_HOST", "127.0.0.1"), int(env.get("KNOWLEDGE_PORT", "8802"))


def build_listeners(env=os.environ) -> list[Listener]:
    """One mTLS listener; empty while the stack is still plain http. Knowledge calls call-state, so it also needs TLS_CLIENT_DIR."""
    if (folder := switch.server_folder(env, calls_services=True)) is None:
        return []
    return [Listener("knowledge", *_address(env), folder, True)]


def main() -> None:
    configure_logging()
    check_secret_env()  # SYNAPSE_REQUIRE_SECRET_FILES=1: a plain credential in the environment stops the start
    try:
        domain_pack.load()
    except domain_pack.DomainPackError as e:
        sys.exit(f"knowledge: {e}")   # a named pack or alias file that does not load: no start, never the built-in values
    domain_pack.active()   # logs the pack and its sha256
    if value := os.environ.get("KNOWLEDGE_GATE_THRESHOLD"):
        gate.configure_threshold(float(value))   # below the hard floor stops startup
    listeners = build_listeners()
    try:
        ground = from_file()
    except ConfigError as e:
        sys.exit(f"knowledge: {e}")   # one line naming the file and entry, never a value; no file, no start
    # tokenizers loads here, not at import: tests import this module without the model files
    from synapse.memory.embed import TokenCounter, model_dir
    count_tokens = TokenCounter(model_dir()).count_tokens   # PASSAGE_TOKEN_CAP counts model tokens; a missing tokenizer.json stops startup
    docstore = DocStore(*store_dirs())
    sync = SyncEngine.open(docstore, ground)
    try:
        purge = PurgeEngine.open(docstore, sync, purge_clients.build(), AnswerLog(db_path()))
    except ConfigError as e:
        sys.exit(f"knowledge: {e}")
    app = create_app(ground, count_tokens, docstore=docstore, sync=sync, purge=purge)
    if listeners:
        serve_tls(app, listeners, policies.KNOWLEDGE)
    else:
        # loopback by default; a container sets KNOWLEDGE_HOST and publishes no port
        serve(app, *_address())


if __name__ == "__main__":
    main()
