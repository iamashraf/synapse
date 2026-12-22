# The console and customer bundles are built here from the lockfile (npm ci verifies each package's integrity hash), never copied from a prebuilt,
# git-ignored dist, so the image cannot ship a stale bundle. Node matches web/.nvmrc and package.json engines.
FROM docker.io/library/node:22.22.0-trixie-slim@sha256:465a8c8f0f4103861bcbcf3e512608394b7155eccb1955425f4ea3f672ddc53e AS web
WORKDIR /web
COPY synapse/console/web/package.json synapse/console/web/package-lock.json ./
RUN npm ci --no-audit --no-fund
# demo build only: --build-arg VITE_DEMO_PHONE=1 bakes the demo phone panel into the customer bundle (unset = production, panel absent)
ARG VITE_DEMO_PHONE
COPY synapse/console/web/ ./
RUN npm run build && npm run build:customer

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
# the web sources (synapse/console/web) are only the input of the web stage above; the final image keeps just the two built bundles
COPY --exclude=console/web synapse/ synapse/
COPY --from=web /web/dist synapse/console/web/dist
COPY --from=web /web/dist-customer synapse/console/web/dist-customer
# the call page (synapse/web/index.html) imports /sdk/livekit-client.esm.mjs: the stock SDK npm ci verified above (package-lock.json pins it)
COPY --from=web /web/node_modules/livekit-client/dist /sdk
COPY prompts/ prompts/
COPY seed/ seed/
# the red team test templates and platform attacks the studio reads (synapse/studio/red_team.py)
COPY redteam/ redteam/
# the model roles; the worker refuses to start without it (synapse/providers/config.py reads /app/deploy/providers.toml)
COPY deploy/providers.toml deploy/providers.toml
COPY deploy/grounding.toml deploy/grounding.toml
# prompts: states.py writes registry.json as 0600 (mkstemp); the non-root app user must be able to read them.
# The mount points: a named volume copies its folder's owner (and mode) on first use; without this the volume is root's and the app cannot write.
# /state, /data/*: call state, console and customer data, the cost summary (compose.demo.yaml), the RAG parameters (console writes, knowledge reads),
# the fixed-line audio the agent replicas share (compose.yaml). tools-audit (demo overlay): owner-only, writable by app. tools-export (demo overlay): the
# console (app) writes it, the agent mounts it read-only. /published: the studio bundle (studio writes, call-state mounts it read-only). /app/flows: the call flows' volume (console writes).
# /var/lib/usage: the usage ledger (compose.yaml, volume `usage`), shared by the agent, the observer and the assistant (owner-only).
RUN chmod -R a+rX /app/prompts \
 && mkdir -p /state /data /data/console /data/customer && chown app /state /data /data/console /data/customer \
 && mkdir -p -m 700 /var/lib/synapse/tools-audit && chown app /var/lib/synapse/tools-audit \
 && mkdir -p /var/lib/synapse/tools-export && chown app /var/lib/synapse/tools-export \
 && mkdir -p /data/usage && chown app /data/usage \
 && mkdir -p /data/retrieval && chown app /data/retrieval \
 && mkdir -p /data/fixed-audio && chown app /data/fixed-audio \
 && mkdir -p /published && chown app /published \
 && mkdir -p /app/flows && chown app /app/flows \
 && mkdir -p -m 700 /var/lib/usage && chown app /var/lib/usage
# set last so a new commit changes only this metadata layer, never the cached ones above
ARG REVISION=unknown
ARG SOURCE=unknown
LABEL org.opencontainers.image.revision=$REVISION org.opencontainers.image.source=$SOURCE
USER app
