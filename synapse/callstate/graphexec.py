"""Call-state's graph engine on Postgres (FLOW_EXEC=graph): LangGraph's stock sync saver, bound for one move to W, the
store's one connection, inside the transaction `mutate` already holds. The call row, the bank rows, the `call.delta`
rows and every checkpoint commit or roll back together (lock-design rule 4; e7 P2).

langgraph is imported inside functions only: call-state imports this module whatever FLOW_EXEC says."""
import contextlib

from synapse.callstate import pgconn


def setup(admin) -> None:
    """The saver's tables and migrations, on the startup's own autocommit connection under K_MIGRATE: its CREATE INDEX
    CONCURRENTLY cannot run in a transaction, and two starters must not apply a migration twice. Never in a request."""
    from langgraph.checkpoint.postgres import PostgresSaver
    PostgresSaver(admin).setup()


def prune(admin, threads) -> None:
    """Keeps each thread's latest checkpoint (still resumable) and deletes the rest. On its own connection: the saver's
    prune opens one transaction per thread with its own isolation level, which cannot nest inside W's transaction."""
    from langgraph.checkpoint.postgres import PostgresSaver
    PostgresSaver(admin).prune(list(threads), strategy="keep_latest")


class PgBinder:
    """Binds the stock saver to W's live connection for one move. Only the thread that owns the open transaction may
    bind (PgConn.raw), and the connection is never kept: a reconnect between moves replaces it."""

    def __init__(self, conn):
        self._conn = conn

    def bind(self, graph):
        from langgraph.checkpoint.postgres import PostgresSaver
        return graph.copy(update={"checkpointer": PostgresSaver(self._conn.raw())})

    @contextlib.contextmanager
    def deadline(self):
        """The client deadline over a whole run: the saver's statements bypass PgConn, so a frozen server must still cut
        the socket and free the app lock (B1's black-holed-server fix)."""
        with pgconn.watchdog.guard(self._conn.raw(), pgconn.DEADLINE_S):
            yield
