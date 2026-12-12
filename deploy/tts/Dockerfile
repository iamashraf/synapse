FROM docker.io/library/python:3.14-slim-trixie@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS models
# static, so left-over intermediate stages can be found by label later (an ARG value would go stale in the build cache)
LABEL com.synapse.stage=models
WORKDIR /build
COPY scripts/verify_manifest.py scripts/
COPY deploy/manifest.toml deploy/
# only the two files this image ships, from the `kokoro` build context scripts/build_images.sh stages; each is checked against its manifest SHA-256
COPY --from=kokoro kokoro-v1.0.onnx voices-v1.0.bin models/
RUN python -c "from scripts.verify_manifest import check, load; ships = {'kokoro-v1.0.onnx', 'voices-v1.0.bin'}; es = [e for e in load()['file'] if e['name'] in ships]; assert {e['name'] for e in es} == ships, es; errs = [x for x in map(check, es) if x]; assert not errs, errs"

FROM docker.io/library/python:3.14-slim-trixie@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 HOME=/home/app \
    TTS_MODEL_DIR=/models PHONEMIZER_ESPEAK_LIBRARY=/usr/lib/aarch64-linux-gnu/libespeak-ng.so.1 ESPEAK_DATA_PATH=/usr/lib/aarch64-linux-gnu/espeak-ng-data
RUN apt-get update && apt-get install -y --no-install-recommends libespeak-ng1 espeak-ng-data \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 1000 --create-home --home-dir /home/app --shell /usr/sbin/nologin app
COPY deploy/tts/requirements.lock /tmp/requirements.lock
RUN pip install --require-hashes --no-deps --only-binary=:all: -r /tmp/requirements.lock && rm /tmp/requirements.lock \
 && python -m pip uninstall -y pip setuptools wheel
COPY --from=models /build/models/kokoro-v1.0.onnx /build/models/voices-v1.0.bin /models/
COPY deploy/tts/server.py /app/server.py
# the standard-library half of the runtime TLS code (asgi, client and proxy need packages this image does not have)
COPY synapse/__init__.py /app/synapse/__init__.py
COPY synapse/tls/__init__.py synapse/tls/certdates.py synapse/tls/files.py synapse/tls/identity.py synapse/tls/policies.py synapse/tls/probe.py /app/synapse/tls/
COPY synapse/pki/__init__.py synapse/pki/leafhours.py synapse/pki/spec.py /app/synapse/pki/
COPY synapse/entry_agent.py /app/synapse/entry_agent.py
ENV PYTHONPATH=/app
ARG REVISION=unknown
ARG SOURCE=unknown
LABEL org.opencontainers.image.revision=$REVISION org.opencontainers.image.source=$SOURCE
USER app
EXPOSE 8712
CMD ["python", "/app/server.py"]
