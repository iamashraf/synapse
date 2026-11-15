FROM docker.io/library/python:3.14-slim-trixie@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 HOME=/home/app
COPY deploy/requirements.lock deploy/requirements-langgraph.lock /tmp/
# the LangGraph flow engine (dependency group langgraph) is a second lock; the pins they share are identical, so pip skips them
RUN pip install --require-hashes --no-deps --only-binary=:all: -r /tmp/requirements.lock \
 && pip install --require-hashes --no-deps --only-binary=:all: -r /tmp/requirements-langgraph.lock \
 && rm /tmp/requirements.lock /tmp/requirements-langgraph.lock \
 && python -m pip uninstall -y pip setuptools wheel \
 && useradd --uid 1000 --create-home --home-dir /home/app --shell /usr/sbin/nologin app
WORKDIR /app
COPY synapse/ synapse/
COPY prompts/ prompts/
# the model roles; the worker refuses to start without it (synapse/providers/config.py reads /app/deploy/providers.toml)
COPY deploy/providers.toml deploy/providers.toml
# states.py writes registry.json as 0600 (mkstemp); the non-root app user must be able to read the prompts
RUN chmod -R a+rX /app/prompts
# a named volume copies this folder's owner on first use; without it the volume is root's and the app cannot write call state
RUN mkdir -p /state /data /data/console /data/customer && chown app /state /data /data/console /data/customer
# the connector-tool audit volume (demo overlay) copies this folder's owner and mode: owner-only, writable by app
RUN mkdir -p -m 700 /var/lib/synapse/tools-audit && chown app /var/lib/synapse/tools-audit
# the tools-only export volume (demo overlay): the console (app) writes it, the agent mounts it read-only
RUN mkdir -p /var/lib/synapse/tools-export && chown app /var/lib/synapse/tools-export
RUN mkdir -p /data/usage && chown app /data/usage  # the cost summary volume (compose.demo.yaml)
USER app
