# Third-party licences

Synapse is Apache-2.0 (see `LICENSE`). This file lists the third-party code, images and models it uses or fetches, with licence and source. Python licences come from installed package metadata (`.venv`, `.venv-stt`) or the PyPI record, normalised to SPDX where the metadata is unambiguous. Model licences come from the Hugging Face model card or the upstream repo, read on 2026-12-12. Nothing under `models/` or `vendor/` is tracked in git (both are in `.gitignore`); the repo fetches them.

## Licence notes

How each copyleft or custom-licensed item reaches a user. This repo is source only: it publishes no images and tracks no model files. Each note is flagged for the owner; none is a legal ruling.

- **Redis 8, MinIO, Grafana (AGPL or tri-licence):** images pulled by digest at setup and run unmodified as separate containers. Not redistributed by this repo.
- **eSpeak NG, `phonemizer-fork` (GPL-3.0):** installed into the TTS image when you build it locally (`scripts/build_images.sh`). Not redistributed unless someone publishes that image.
- **`psycopg` (LGPL-3.0):** a pip dependency installed at build time, used unmodified. Not vendored.
- **LiveKit Model Licence (turn detector):** the model appears to be embedded in the `livekit-local-inference` wheel's native module (no download URL in it), installed by pip and used only with LiveKit Agents. Not redistributed.
- **Llama 3.1 (Community Licence):** optional; the user pulls it with Ollama on the local profile. Not redistributed.
- **Whisper MLX conversion (no stated licence):** `mlx-audio` downloads it from Hugging Face into the Hugging Face cache on first use; `deploy/manifest.toml` pins its hash. Upstream weights are MIT. Not redistributed.

## Needs owner review

Copyleft, custom, attribution and unverified items. Items marked "image" matter only if you publish built images, not if you publish source.

| Item | Licence | Why it matters for open sourcing |
|---|---|---|
| Redis image 8.10 (Langfuse store) | RSALv2 OR SSPL-1.0 OR AGPL-3.0-only (tri-licence since Redis 8) | Not OSI-permissive. Used unmodified as a separate container, so the source repo is unaffected. Publishing an image brings AGPL or SSPL duties. Redis 7.2 and older are BSD-3-Clause. |
| MinIO image (chainguard, Langfuse blob store) | AGPL-3.0 (upstream repo; Chainguard build not checked separately) | Network copyleft. Same position as Redis: separate container, fine for source, a duty if you ship the image. |
| Grafana image (`grafana/grafana`, otel profile, held until approved) | AGPL-3.0-only | Network copyleft. Same position as Redis and MinIO: separate container, run unmodified, fine for source, a duty if you ship the image. |
| `phonemizer-fork` 3.3.1 / 3.3.2 | GPL-3.0-or-later | Imported by `kokoro-onnx` and `misaki` in the TTS image and the host Whisper server. GPL covers the TTS image as a combined work if you distribute it. Does not touch the app image. |
| eSpeak NG (`libespeak-ng1`, `espeak-ng-data` in the TTS image; also bundled in the `espeakng-loader` wheel) | GPL-3.0 (upstream repo) | Same TTS-image question as `phonemizer-fork`. The `espeakng-loader` wheel itself is MIT but ships the GPL library. |
| `psycopg`, `psycopg-binary`, `psycopg-pool` | LGPL-3.0-only | In the app image. Used as an unmodified library, which LGPL allows. Anyone who ships the image must allow replacing it and pass on the LGPL text. |
| `num2words` (LGPL-2.1), `pycountry` (LGPL-2.1-only), `soxr` (LGPL-2.1-or-later) | LGPL | Host-only Whisper server (`deploy/stt`), not in any image. Low risk. |
| `certifi`, `tqdm`, `orjson` (app, langgraph); `hypothesis` (dev); `lightningcss` (npm build tool) | MPL-2.0 (some AND MIT or Apache) | File-level copyleft. Unmodified use is fine. Keep the licence text if you redistribute. |
| `livekit-local-inference` 0.2.7 model files (end-of-turn detector, `local_inference.init_eot()` in `synapse/workers/common.py`) | Code Apache-2.0; models under LiveKit Model Licence (`LicenseRef-LiveKit-Model`) | Custom. May be used only with LiveKit Agents, never standalone or with another framework. Output may not train non-LiveKit models. Redistribution must keep the notice. Synapse fits today. A fork that drops LiveKit Agents would not. |
| Llama 3.1 8B (`llama3.1:8b`, local profile voice role) | Llama 3.1 Community Licence (custom) | Not shipped. The user pulls it with Ollama. The licence has an acceptable use policy, a "Built with Llama" notice and a 700M monthly-user clause. Document it as optional. |
| `wespeaker-resnet34-lm.onnx` (voiceprint) | CC-BY-4.0 (model card); WeSpeaker code Apache-2.0 | Needs attribution. Credited in `docs/ref-model-attributions.md`. |
| Parakeet TDT 0.6B v3 (opt-in STT trial) | CC-BY-4.0 | Needs attribution. Already credited in `docs/ref-model-attributions.md`. |
| Whisper large-v3-turbo MLX conversion (`mlx-community/whisper-large-v3-turbo-asr-fp16`) | Upstream `openai/whisper-large-v3-turbo` is MIT. The conversion's own card declares no licence. | `deploy/manifest.toml` still says "unverified". The upstream MIT is verified, the conversion repo is silent. |
| Langfuse images 4.79.0 | MIT, except `ee/` directories under a separate Langfuse enterprise licence | Images are unmodified and not part of this repo. Check the `ee/` terms if you host Langfuse for others. |
| Go modules `github.com/hashicorp/go-cleanhttp`, `go-retryablehttp`, `go-version`, `golang-lru`, `golang-lru/v2` (LiveKit image) | MPL-2.0 | File-level copyleft, compiled unmodified into the LiveKit binary. Keep the licence text if you publish the image. See [Go modules](#go-modules). |
| npm `lightningcss` (console build tool), `dompurify` (`MPL-2.0 OR Apache-2.0`, SDK dev tree) | MPL-2.0 | Dev and build only, not in the shipped bundle. |
| npm `caniuse-lite` | CC-BY-4.0 | Browser data, dev only (console and SDK). |
| npm `machina` (SDK runtime) and `machina-*` (SDK dev) | `MIT OR GPL` | Dual licence; take MIT. |
| Debian, Alpine and Node base-image packages | many licences, including GPL | Normal for base images. No per-package scan was done. Run Trivy or `syft` on the built images if you publish them. |

## Files tracked in this repo

The only third-party files in git are the IBM Plex fonts (SIL OFL 1.1) under `synapse/console/web/fonts/`. Their notice is `synapse/console/web/THIRD_PARTY_NOTICES.md`.

## Python

Counts are unique name and version pairs across the tables below. A package pinned at the same version in several locks appears once, in the first table. Source links go to the PyPI release page. Each licence was read from `.venv`, `.venv-stt` or the PyPI record; none is a guess. Dependencies of the dependencies that are not pinned in a `pyproject.toml` here are not listed.


### Synapse app image and host (pyproject.toml dependencies, plus the pki group)

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| aiofiles | 25.1.0 | Apache-2.0 | https://pypi.org/project/aiofiles/25.1.0/ |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 | https://pypi.org/project/aiohappyeyeballs/2.7.1/ |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT | https://pypi.org/project/aiohttp/3.14.5/ |
| aiosignal | 1.4.0 | Apache-2.0 | https://pypi.org/project/aiosignal/1.4.0/ |
| annotated-doc | 0.0.6 | MIT | https://pypi.org/project/annotated-doc/0.0.6/ |
| annotated-types | 0.8.0 | MIT | https://pypi.org/project/annotated-types/0.8.0/ |
| anthropic | 1.17.0 | MIT | https://pypi.org/project/anthropic/1.17.0/ |
| anyio | 4.16.0 | MIT | https://pypi.org/project/anyio/4.16.0/ |
| attrs | 26.1.0 | MIT | https://pypi.org/project/attrs/26.1.0/ |
| backoff | 2.2.1 | MIT | https://pypi.org/project/backoff/2.2.1/ |
| av | 19.0.2 | BSD-3-Clause | https://pypi.org/project/av/19.0.2/ |
| certifi | 2026.10.23 | MPL-2.0 | https://pypi.org/project/certifi/2026.10.23/ |
| cffi | 2.1.1 | MIT-0 | https://pypi.org/project/cffi/2.1.1/ |
| charset-normalizer | 3.5.2 | MIT | https://pypi.org/project/charset-normalizer/3.5.2/ |
| click | 8.5.1 | BSD-3-Clause | https://pypi.org/project/click/8.5.1/ |
| colorama | 0.4.6 | BSD-3-Clause | https://pypi.org/project/colorama/0.4.6/ |
| docstring-parser | 0.18.0 | MIT | https://pypi.org/project/docstring-parser/0.18.0/ |
| distro | 1.9.0 | Apache-2.0 | https://pypi.org/project/distro/1.9.0/ |
| eval-type-backport | 0.4.0 | MIT | https://pypi.org/project/eval-type-backport/0.4.0/ |
| fastapi | 0.162.4 | MIT | https://pypi.org/project/fastapi/0.162.4/ |
| filelock | 4.2.9 | MIT | https://pypi.org/project/filelock/4.2.9/ |
| flatbuffers | 25.12.19 | Apache-2.0 | https://pypi.org/project/flatbuffers/25.12.19/ |
| frozenlist | 1.8.0 | Apache-2.0 | https://pypi.org/project/frozenlist/1.8.0/ |
| fsspec | 2026.9.0 | BSD-3-Clause | https://pypi.org/project/fsspec/2026.9.0/ |
| googleapis-common-protos | 1.76.0 | Apache-2.0 | https://pypi.org/project/googleapis-common-protos/1.76.0/ |
| grpcio | 1.85.1 | Apache-2.0 | https://pypi.org/project/grpcio/1.85.1/ |
| h2 | 4.4.1 | MIT | https://pypi.org/project/h2/4.4.1/ |
| h11 | 0.16.0 | MIT | https://pypi.org/project/h11/0.16.0/ |
| hf-xet | 1.8.0 | Apache-2.0 | https://pypi.org/project/hf-xet/1.8.0/ |
| hpack | 4.2.0 | MIT | https://pypi.org/project/hpack/4.2.0/ |
| httpcore | 1.0.9 | BSD-3-Clause | https://pypi.org/project/httpcore/1.0.9/ |
| httpcore2 | 2.16.0 | BSD-3-Clause | https://pypi.org/project/httpcore2/2.16.0/ |
| httpx | 0.28.1 | BSD-3-Clause | https://pypi.org/project/httpx/0.28.1/ |
| httpx2 | 2.16.0 | BSD-3-Clause | https://pypi.org/project/httpx2/2.16.0/ |
| huggingface-hub | 2.4.0 | Apache-2.0 | https://pypi.org/project/huggingface-hub/2.4.0/ |
| hyperframe | 6.1.0 | MIT | https://pypi.org/project/hyperframe/6.1.0/ |
| idna | 3.20 | BSD-3-Clause | https://pypi.org/project/idna/3.20/ |
| jiter | 0.19.0 | MIT | https://pypi.org/project/jiter/0.19.0/ |
| json-repair | 0.63.5 | MIT | https://pypi.org/project/json-repair/0.63.5/ |
| kaldi-native-fbank | 1.23.0 | Apache-2.0 | https://pypi.org/project/kaldi-native-fbank/1.23.0/ |
| cryptography | 50.0.2 | Apache-2.0 | https://pypi.org/project/cryptography/50.0.2/ |
| livekit | 1.2.0 | Apache-2.0 | https://pypi.org/project/livekit/1.2.0/ |
| livekit-agents | 1.8.11 | Apache-2.0 | https://pypi.org/project/livekit-agents/1.8.11/ |
| livekit-api | 1.2.2 | Apache-2.0 | https://pypi.org/project/livekit-api/1.2.2/ |
| livekit-blingfire | 1.2.0 | Apache-2.0 | https://pypi.org/project/livekit-blingfire/1.2.0/ |
| livekit-local-inference | 0.2.7 | Apache-2.0 (code); LiveKit Model License (model files) | https://pypi.org/project/livekit-local-inference/0.2.7/ |
| livekit-plugins-anthropic | 1.8.11 | Apache-2.0 | https://pypi.org/project/livekit-plugins-anthropic/1.8.11/ |
| livekit-plugins-openai | 1.8.11 | Apache-2.0 | https://pypi.org/project/livekit-plugins-openai/1.8.11/ |
| livekit-plugins-silero | 1.8.11 | Apache-2.0 | https://pypi.org/project/livekit-plugins-silero/1.8.11/ |
| livekit-protocol | 1.1.31 | Apache-2.0 | https://pypi.org/project/livekit-protocol/1.1.31/ |
| markdown-it-py | 4.3.0 | MIT | https://pypi.org/project/markdown-it-py/4.3.0/ |
| mem0ai | 2.2.1 | Apache-2.0 | https://pypi.org/project/mem0ai/2.2.1/ |
| mdurl | 0.1.2 | MIT | https://pypi.org/project/mdurl/0.1.2/ |
| multidict | 7.2.1 | Apache-2.0 | https://pypi.org/project/multidict/7.2.1/ |
| nest-asyncio | 1.6.0 | BSD-2-Clause | https://pypi.org/project/nest-asyncio/1.6.0/ |
| numpy | 2.5.4 | Apache-2.0 | https://pypi.org/project/numpy/2.5.4/ |
| onnxruntime | 1.31.1 | MIT | https://pypi.org/project/onnxruntime/1.31.1/ |
| openai | 3.49.0 | Apache-2.0 | https://pypi.org/project/openai/3.49.0/ |
| opentelemetry-api | 1.45.2 | Apache-2.0 | https://pypi.org/project/opentelemetry-api/1.45.2/ |
| opentelemetry-exporter-http-transport | 0.66b2 | Apache-2.0 | https://pypi.org/project/opentelemetry-exporter-http-transport/0.66b2/ |
| opentelemetry-exporter-otlp | 1.45.2 | Apache-2.0 | https://pypi.org/project/opentelemetry-exporter-otlp/1.45.2/ |
| opentelemetry-exporter-otlp-common | 0.66b2 | Apache-2.0 | https://pypi.org/project/opentelemetry-exporter-otlp-common/0.66b2/ |
| opentelemetry-exporter-otlp-proto-common | 1.45.2 | Apache-2.0 | https://pypi.org/project/opentelemetry-exporter-otlp-proto-common/1.45.2/ |
| opentelemetry-exporter-otlp-proto-grpc | 1.45.2 | Apache-2.0 | https://pypi.org/project/opentelemetry-exporter-otlp-proto-grpc/1.45.2/ |
| opentelemetry-exporter-otlp-proto-http | 1.45.2 | Apache-2.0 | https://pypi.org/project/opentelemetry-exporter-otlp-proto-http/1.45.2/ |
| opentelemetry-proto | 1.45.2 | Apache-2.0 | https://pypi.org/project/opentelemetry-proto/1.45.2/ |
| opentelemetry-sdk | 1.45.2 | Apache-2.0 | https://pypi.org/project/opentelemetry-sdk/1.45.2/ |
| opentelemetry-semantic-conventions | 0.66b2 | Apache-2.0 | https://pypi.org/project/opentelemetry-semantic-conventions/0.66b2/ |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | https://pypi.org/project/packaging/26.3/ |
| pillow | 13.0.0 | MIT-CMU | https://pypi.org/project/pillow/13.0.0/ |
| portalocker | 4.4.2 | BSD-3-Clause | https://pypi.org/project/portalocker/4.4.2/ |
| posthog | 7.86.6 | MIT | https://pypi.org/project/posthog/7.86.6/ |
| prometheus-client | 0.26.0 | Apache-2.0 AND BSD-2-Clause | https://pypi.org/project/prometheus-client/0.26.0/ |
| propcache | 0.5.4 | Apache-2.0 | https://pypi.org/project/propcache/0.5.4/ |
| protobuf | 6.33.6 | BSD-3-Clause | https://pypi.org/project/protobuf/6.33.6/ |
| psutil | 7.2.2 | BSD-3-Clause | https://pypi.org/project/psutil/7.2.2/ |
| psycopg | 3.3.9 | LGPL-3.0-only | https://pypi.org/project/psycopg/3.3.9/ |
| psycopg-binary | 3.3.9 | LGPL-3.0-only | https://pypi.org/project/psycopg-binary/3.3.9/ |
| pycparser | 3.12 | BSD-3-Clause | https://pypi.org/project/pycparser/3.12/ |
| pydantic | 2.14.3 | MIT | https://pypi.org/project/pydantic/2.14.3/ |
| pydantic-core | 2.50.4 | MIT | https://pypi.org/project/pydantic-core/2.50.4/ |
| pygments | 2.21.0 | BSD-2-Clause | https://pypi.org/project/pygments/2.21.0/ |
| pyjwt | 2.15.1 | MIT | https://pypi.org/project/pyjwt/2.15.1/ |
| pypdf | 6.21.4 | BSD-3-Clause | https://pypi.org/project/pypdf/6.21.4/ |
| pyyaml | 6.0.3 | MIT | https://pypi.org/project/pyyaml/6.0.3/ |
| pytz | 2026.6 | MIT | https://pypi.org/project/pytz/2026.6/ |
| qdrant-client | 1.20.0 | Apache-2.0 | https://pypi.org/project/qdrant-client/1.20.0/ |
| requests | 2.34.2 | Apache-2.0 | https://pypi.org/project/requests/2.34.2/ |
| rich | 15.0.0 | MIT | https://pypi.org/project/rich/15.0.0/ |
| shellingham | 1.5.4 | ISC | https://pypi.org/project/shellingham/1.5.4/ |
| sniffio | 1.3.1 | MIT OR Apache-2.0 | https://pypi.org/project/sniffio/1.3.1/ |
| sqlalchemy | 2.1.8 | MIT | https://pypi.org/project/sqlalchemy/2.1.8/ |
| sounddevice | 0.5.6 | MIT | https://pypi.org/project/sounddevice/0.5.6/ |
| starlette | 1.10.0 | BSD-3-Clause | https://pypi.org/project/starlette/1.10.0/ |
| tokenizers | 0.23.3 | Apache-2.0 | https://pypi.org/project/tokenizers/0.23.3/ |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | https://pypi.org/project/tqdm/4.70.1/ |
| truststore | 0.10.5 | MIT | https://pypi.org/project/truststore/0.10.5/ |
| typer | 0.29.0 | MIT | https://pypi.org/project/typer/0.29.0/ |
| types-protobuf | 7.35.1.20260906 | Apache-2.0 | https://pypi.org/project/types-protobuf/7.35.1.20260906/ |
| typing-extensions | 4.16.0 | PSF-2.0 | https://pypi.org/project/typing-extensions/4.16.0/ |
| typing-inspection | 0.4.5 | MIT | https://pypi.org/project/typing-inspection/0.4.5/ |
| urllib3 | 2.8.0 | MIT | https://pypi.org/project/urllib3/2.8.0/ |
| uvicorn | 0.54.0 | BSD-3-Clause | https://pypi.org/project/uvicorn/0.54.0/ |
| watchfiles | 1.3.0 | MIT | https://pypi.org/project/watchfiles/1.3.0/ |
| yarl | 1.25.1 | Apache-2.0 | https://pypi.org/project/yarl/1.25.1/ |
| mcp | 1.30.0 | MIT | https://pypi.org/project/mcp/1.30.0/ |

### LangGraph flow engine (group langgraph, worker image, deploy/requirements-langgraph.lock)

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| jsonpatch | 1.38 | BSD-3-Clause | https://pypi.org/project/jsonpatch/1.38/ |
| jsonpointer | 3.6 | BSD-3-Clause | https://pypi.org/project/jsonpointer/3.6/ |
| langchain-core | 1.7.3 | MIT | https://pypi.org/project/langchain-core/1.7.3/ |
| langchain-protocol | 0.0.20 | MIT | https://pypi.org/project/langchain-protocol/0.0.20/ |
| langgraph | 1.2.18 | MIT | https://pypi.org/project/langgraph/1.2.18/ |
| langgraph-checkpoint | 4.3.1 | MIT | https://pypi.org/project/langgraph-checkpoint/4.3.1/ |
| langgraph-checkpoint-postgres | 3.2.1 | MIT | https://pypi.org/project/langgraph-checkpoint-postgres/3.2.1/ |
| langgraph-prebuilt | 1.1.1 | MIT | https://pypi.org/project/langgraph-prebuilt/1.1.1/ |
| langgraph-sdk | 0.4.10 | MIT | https://pypi.org/project/langgraph-sdk/0.4.10/ |
| langsmith | 0.14.16 | MIT | https://pypi.org/project/langsmith/0.14.16/ |
| orjson | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) | https://pypi.org/project/orjson/3.13.0/ |
| ormsgpack | 1.13.0 | Apache-2.0 OR MIT | https://pypi.org/project/ormsgpack/1.13.0/ |
| psycopg-pool | 3.3.3 | LGPL-3.0-only | https://pypi.org/project/psycopg-pool/3.3.3/ |
| requests-toolbelt | 1.0.0 | Apache-2.0 | https://pypi.org/project/requests-toolbelt/1.0.0/ |
| tenacity | 9.2.1 | Apache-2.0 | https://pypi.org/project/tenacity/9.2.1/ |
| uuid-utils | 0.19.0 | BSD-3-Clause | https://pypi.org/project/uuid-utils/0.19.0/ |
| websockets | 17.3 | BSD-3-Clause | https://pypi.org/project/websockets/17.3/ |
| xxhash | 4.0.2 | BSD-2-Clause | https://pypi.org/project/xxhash/4.0.2/ |
| zstandard | 0.25.0 | BSD-3-Clause | https://pypi.org/project/zstandard/0.25.0/ |

### Prompt optimiser (group optimiser, deploy/requirements-optimiser.lock, separate image or host)

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| gepa | 0.1.4 | MIT | https://pypi.org/project/gepa/0.1.4/ |

### Development only (group dev, not in any image)

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| hypothesis | 6.150.0 | MPL-2.0 | https://pypi.org/project/hypothesis/6.150.0/ |
| iniconfig | 2.3.1 | MIT | https://pypi.org/project/iniconfig/2.3.1/ |
| pluggy | 1.7.0 | MIT | https://pypi.org/project/pluggy/1.7.0/ |
| pytest | 9.2.0 | MIT | https://pypi.org/project/pytest/9.2.0/ |

### Text-to-speech image (deploy/tts/pyproject.toml)

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| babel | 2.18.0 | BSD-3-Clause | https://pypi.org/project/babel/2.18.0/ |
| cloudpickle | 3.1.2 | BSD-3-Clause | https://pypi.org/project/cloudpickle/3.1.2/ |
| colorlog | 6.12.0 | MIT | https://pypi.org/project/colorlog/6.12.0/ |
| csvw | 4.2.0 | Apache-2.0 | https://pypi.org/project/csvw/4.2.0/ |
| dlinfo | 2.0.0 | MIT | https://pypi.org/project/dlinfo/2.0.0/ |
| espeakng-loader | 0.2.4 | MIT (wheel bundles eSpeak NG, GPL-3.0) | https://pypi.org/project/espeakng-loader/0.2.4/ |
| isodate | 0.7.2 | BSD-3-Clause | https://pypi.org/project/isodate/0.7.2/ |
| joblib | 1.6.0 | BSD-3-Clause | https://pypi.org/project/joblib/1.6.0/ |
| jsonschema | 4.26.0 | MIT | https://pypi.org/project/jsonschema/4.26.0/ |
| jsonschema-specifications | 2025.9.1 | MIT | https://pypi.org/project/jsonschema-specifications/2025.9.1/ |
| kokoro-onnx | 0.4.7 | MIT | https://pypi.org/project/kokoro-onnx/0.4.7/ |
| language-tags | 1.3.2 | MIT | https://pypi.org/project/language-tags/1.3.2/ |
| phonemizer-fork | 3.3.1 | GPL-3.0-or-later | https://pypi.org/project/phonemizer-fork/3.3.1/ |
| protobuf | 7.36.2 | BSD-3-Clause | https://pypi.org/project/protobuf/7.36.2/ |
| pyparsing | 3.3.3 | MIT | https://pypi.org/project/pyparsing/3.3.3/ |
| python-dateutil | 4.0.0 | Apache-2.0 | https://pypi.org/project/python-dateutil/4.0.0/ |
| rdflib | 7.6.0 | BSD-3-Clause | https://pypi.org/project/rdflib/7.6.0/ |
| referencing | 0.37.0 | MIT | https://pypi.org/project/referencing/0.37.0/ |
| regex | 2026.11.9 | Apache-2.0 | https://pypi.org/project/regex/2026.11.9/ |
| rfc3986 | 1.5.0 | Apache-2.0 | https://pypi.org/project/rfc3986/1.5.0/ |
| rpds-py | 2026.9.1 | MIT | https://pypi.org/project/rpds-py/2026.9.1/ |
| segments | 2.4.0 | Apache-2.0 | https://pypi.org/project/segments/2.4.0/ |
| termcolor | 3.3.0 | MIT | https://pypi.org/project/termcolor/3.3.0/ |
| tzdata | 2026.6 | Apache-2.0 | https://pypi.org/project/tzdata/2026.6/ |
| uritemplate | 4.2.0 | Apache-2.0 | https://pypi.org/project/uritemplate/4.2.0/ |

### Whisper server, host-native macOS (deploy/stt/pyproject.toml)

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| addict | 2.4.0 | MIT | https://pypi.org/project/addict/2.4.0/ |
| annotated-doc | 0.0.5 | MIT | https://pypi.org/project/annotated-doc/0.0.5/ |
| blis | 1.3.4 | BSD-3-Clause | https://pypi.org/project/blis/1.3.4/ |
| catalogue | 2.0.10 | MIT | https://pypi.org/project/catalogue/2.0.10/ |
| cloudpathlib | 0.26.0 | MIT | https://pypi.org/project/cloudpathlib/0.26.0/ |
| confection | 1.3.4 | MIT | https://pypi.org/project/confection/1.3.4/ |
| curated-tokenizers | 0.0.10 | MIT | https://pypi.org/project/curated-tokenizers/0.0.10/ |
| curated-transformers | 0.1.1 | MIT | https://pypi.org/project/curated-transformers/0.1.1/ |
| cymem | 2.0.16 | MIT | https://pypi.org/project/cymem/2.0.16/ |
| docopt | 0.6.2 | MIT | https://pypi.org/project/docopt/0.6.2/ |
| fastapi | 0.162.2 | MIT | https://pypi.org/project/fastapi/0.162.2/ |
| httptools | 0.9.0 | MIT | https://pypi.org/project/httptools/0.9.0/ |
| jinja2 | 3.1.6 | BSD-3-Clause | https://pypi.org/project/jinja2/3.1.6/ |
| markdown-it-py | 4.2.0 | MIT | https://pypi.org/project/markdown-it-py/4.2.0/ |
| markupsafe | 3.0.4 | BSD-3-Clause | https://pypi.org/project/markupsafe/3.0.4/ |
| miniaudio | 1.72 | MIT | https://pypi.org/project/miniaudio/1.72/ |
| misaki | 0.9.4 | Apache-2.0 | https://pypi.org/project/misaki/0.9.4/ |
| mistral-common | 1.9.1 | Apache-2.0 | https://pypi.org/project/mistral-common/1.9.1/ |
| mlx | 0.32.4 | MIT | https://pypi.org/project/mlx/0.32.4/ |
| mlx-audio | 0.6.4 | MIT | https://pypi.org/project/mlx-audio/0.6.4/ |
| mlx-metal | 0.32.4 | MIT | https://pypi.org/project/mlx-metal/0.32.4/ |
| mpmath | 1.3.0 | BSD-3-Clause | https://pypi.org/project/mpmath/1.3.0/ |
| murmurhash | 1.0.16 | MIT | https://pypi.org/project/murmurhash/1.0.16/ |
| networkx | 3.7 | BSD-3-Clause | https://pypi.org/project/networkx/3.7/ |
| num2words | 0.5.14 | LGPL-2.1 | https://pypi.org/project/num2words/0.5.14/ |
| phonemizer-fork | 3.3.2 | GPL-3.0-or-later | https://pypi.org/project/phonemizer-fork/3.3.2/ |
| preshed | 3.0.15 | MIT | https://pypi.org/project/preshed/3.0.15/ |
| pycountry | 26.2.16 | LGPL-2.1-only | https://pypi.org/project/pycountry/26.2.16/ |
| pydantic-extra-types | 2.11.1 | MIT | https://pypi.org/project/pydantic-extra-types/2.11.1/ |
| python-dotenv | 1.2.4 | BSD-3-Clause | https://pypi.org/project/python-dotenv/1.2.4/ |
| python-multipart | 0.0.33 | Apache-2.0 | https://pypi.org/project/python-multipart/0.0.33/ |
| regex | 2026.11.7 | Apache-2.0 AND CNRI-Python | https://pypi.org/project/regex/2026.11.7/ |
| safetensors | 0.8.0 | Apache-2.0 | https://pypi.org/project/safetensors/0.8.0/ |
| scipy | 1.18.1 | BSD-3-Clause | https://pypi.org/project/scipy/1.18.1/ |
| sentencepiece | 0.2.3 | Apache-2.0 | https://pypi.org/project/sentencepiece/0.2.3/ |
| setuptools | 80.10.2 | MIT | https://pypi.org/project/setuptools/80.10.2/ |
| smart-open | 9.0.2 | MIT | https://pypi.org/project/smart-open/9.0.2/ |
| soundfile | 0.14.0 | BSD-3-Clause | https://pypi.org/project/soundfile/0.14.0/ |
| soxr | 1.1.0 | LGPL-2.1-or-later | https://pypi.org/project/soxr/1.1.0/ |
| spacy | 3.8.18 | MIT | https://pypi.org/project/spacy/3.8.18/ |
| spacy-curated-transformers | 0.3.1 | MIT | https://pypi.org/project/spacy-curated-transformers/0.3.1/ |
| spacy-legacy | 3.0.12 | MIT | https://pypi.org/project/spacy-legacy/3.0.12/ |
| spacy-loggers | 1.0.5 | MIT | https://pypi.org/project/spacy-loggers/1.0.5/ |
| srsly | 2.5.6 | MIT | https://pypi.org/project/srsly/2.5.6/ |
| sympy | 1.14.0 | BSD-3-Clause | https://pypi.org/project/sympy/1.14.0/ |
| thinc | 8.3.14 | MIT | https://pypi.org/project/thinc/8.3.14/ |
| tiktoken | 0.14.0 | MIT | https://pypi.org/project/tiktoken/0.14.0/ |
| torch | 2.15.0 | ISC | https://pypi.org/project/torch/2.15.0/ |
| transformers | 5.22.2 | Apache-2.0 | https://pypi.org/project/transformers/5.22.2/ |
| typer | 0.28.0 | MIT | https://pypi.org/project/typer/0.28.0/ |
| uvloop | 0.23.0 | Apache-2.0 | https://pypi.org/project/uvloop/0.23.0/ |
| wasabi | 1.1.3 | MIT | https://pypi.org/project/wasabi/1.1.3/ |
| weasel | 1.0.1 | MIT | https://pypi.org/project/weasel/1.0.1/ |
| webrtcvad | 2.0.10 | MIT | https://pypi.org/project/webrtcvad/2.0.10/ |
| websockets | 17.4 | BSD-3-Clause | https://pypi.org/project/websockets/17.4/ |
| wrapt | 2.5.2 | BSD-2-Clause | https://pypi.org/project/wrapt/2.5.2/ |

## npm

Licences come from the installed `node_modules/<pkg>/package.json`. Console lockfile: `synapse/console/web/package-lock.json`. No root `package.json` exists.

### Runtime (shipped in the console bundle), `synapse/console/web`

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| @base-ui/react | 1.9.0 | MIT | https://www.npmjs.com/package/@base-ui/react/v/1.9.0 |
| @tanstack/react-query | 5.105.0 | MIT | https://www.npmjs.com/package/@tanstack/react-query/v/5.105.0 |
| @xyflow/react | 12.12.0 | MIT | https://www.npmjs.com/package/@xyflow/react/v/12.12.0 |
| livekit-client | 2.26.3 | Apache-2.0 | https://www.npmjs.com/package/livekit-client/v/2.26.3 (the call page SDK by default; QUIC mode swaps in the fork, see Forks) |
| react | 19.3.1 | MIT | https://www.npmjs.com/package/react/v/19.3.1 |
| react-dom | 19.3.1 | MIT | https://www.npmjs.com/package/react-dom/v/19.3.1 |

### Dev and build only, `synapse/console/web`

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| @eslint/js | 10.0.1 | MIT | https://www.npmjs.com/package/@eslint/js/v/10.0.1 |
| @testing-library/dom | 10.4.2 | MIT | https://www.npmjs.com/package/@testing-library/dom/v/10.4.2 |
| @testing-library/react | 16.3.3 | MIT | https://www.npmjs.com/package/@testing-library/react/v/16.3.3 |
| @testing-library/user-event | 14.6.8 | MIT | https://www.npmjs.com/package/@testing-library/user-event/v/14.6.8 |
| @types/node | 26.6.6 | MIT | https://www.npmjs.com/package/@types/node/v/26.6.6 |
| @types/react | 19.3.0 | MIT | https://www.npmjs.com/package/@types/react/v/19.3.0 |
| @types/react-dom | 19.3.0 | MIT | https://www.npmjs.com/package/@types/react-dom/v/19.3.0 |
| @vitejs/plugin-react | 6.1.2 | MIT | https://www.npmjs.com/package/@vitejs/plugin-react/v/6.1.2 |
| eslint | 10.14.0 | MIT | https://www.npmjs.com/package/eslint/v/10.14.0 |
| eslint-plugin-react-hooks | 7.1.1 | MIT | https://www.npmjs.com/package/eslint-plugin-react-hooks/v/7.1.1 |
| jsdom | 30.1.3 | MIT | https://www.npmjs.com/package/jsdom/v/30.1.3 |
| typescript | 6.0.3 | Apache-2.0 | https://www.npmjs.com/package/typescript/v/6.0.3 |
| typescript-eslint | 8.72.1 | MIT | https://www.npmjs.com/package/typescript-eslint/v/8.72.1 |
| vite | 8.3.5 | MIT | https://www.npmjs.com/package/vite/v/8.3.5 |
| vitest | 5.0.5 | MIT | https://www.npmjs.com/package/vitest/v/5.0.5 |

The `overrides` entries `jose` 6.2.14 and `sdp` 3.2.2 are not installed at the top level, so their licences are not verified here.

Installed tree summary (top-level packages of `synapse/console/web/node_modules`, 259 packages): MIT 198, Apache-2.0 21, ISC 18, BSD-2-Clause 8, BSD-3-Clause 5, MPL-2.0 2 (`lightningcss`, build tool), MIT-0 2, 0BSD 1, BlueOak-1.0.0 1, CC0-1.0 1, `(Apache-2.0 AND BSD-3-Clause)` 1, CC-BY-4.0 1 (`caniuse-lite`, data). No GPL or AGPL.

### Full tree scan, 2026-12-13

Every installed package, read from each `package.json` (or the LICENSE file when the field says "see licence"). `vendor/client-sdk-js` comes from `pnpm licenses list --json`. A row counts each name and version once.

| Tree | Packages | Licences (count) | Non-permissive or unclear |
|---|---|---|---|
| `synapse/console/web` (51 runtime per the lockfile, rest dev) | 266 | MIT 202, Apache-2.0 22, ISC 19, BSD-2-Clause 8, BSD-3-Clause 5, MIT-0 2, MPL-2.0 2, BlueOak-1.0.0 2, CC0-1.0 1, 0BSD 1, `Apache-2.0 AND BSD-3-Clause` 1, CC-BY-4.0 1 | `lightningcss`, `lightningcss-darwin-arm64` (MPL-2.0, dev); `caniuse-lite` (CC-BY-4.0, dev) |
| `vendor/client-sdk-js` (23 runtime, rest dev) | 857 | MIT 694, ISC 62, Apache-2.0 39, BSD-2-Clause 18, BSD-3-Clause 16, BlueOak-1.0.0 6, `MIT OR Apache-2.0` 5, `MIT OR GPL` 4, CC0-1.0 2, MPL-2.0 2, MIT-0 1, 0BSD 1, Unlicense 1, Python-2.0 1, CC-BY-4.0 1, `MPL-2.0 OR Apache-2.0` 1, `Apache-2.0 AND BSD-3-Clause` 1, unknown 2 | `machina` (runtime) and `eslint-plugin-machina`, `machina-inspect`, `machina-test` (`MIT OR GPL`); `lightningcss` x2 (MPL-2.0, dev); `dompurify` (`MPL-2.0 OR Apache-2.0`, dev); `caniuse-lite` (CC-BY-4.0, dev); `khroma`, `spawndamnit` (no SPDX field; their LICENSE files are MIT) |

No AGPL, SSPL or EPL package, and no package without a licence. The full per-package list is not kept: it passes 1,100 rows.

### e2e (dev only), `e2e/package.json`

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| @playwright/test | 1.65.0 | Apache-2.0 | https://www.npmjs.com/package/@playwright/test/v/1.65.0 |
| agent-browser | 0.45.0 | Apache-2.0 | https://www.npmjs.com/package/agent-browser/v/0.45.0 |

## Go modules

The LiveKit image compiles the forks `vendor/livekit-quic` and `vendor/moqtransport-quic`. Their build graph (`go list -deps ./...`, test-only modules left out) holds 127 third-party modules. Licences come from each module's LICENSE file in the Go module cache. Full list: [docs/ref-licences-go.md](docs/ref-licences-go.md).

| Licence | Count | Notable modules |
|---|---|---|
| MIT | 60 | `github.com/quic-go/quic-go`, `go.uber.org/zap`, `github.com/gammazero/deque` |
| Apache-2.0 | 35 | `github.com/livekit/protocol`, `github.com/prometheus/client_golang`, `go.opentelemetry.io/otel` |
| BSD-3-Clause | 23 | `golang.org/x/*`, `google.golang.org/protobuf` |
| MPL-2.0 | 5 | `github.com/hashicorp/go-cleanhttp`, `go-retryablehttp`, `go-version`, `golang-lru`, `golang-lru/v2` |
| BSD-2-Clause | 4 | `github.com/redis/go-redis/v9`, `github.com/gorilla/websocket`, `github.com/pkg/errors` |

Modules counted once per name and version; the two forks pin different versions of some `golang.org/x` modules and `quic-go`.

No GPL, LGPL, AGPL, EPL or SSPL module, and none without a licence file. The forks' `go.mod` graphs name about 100 more modules that the build never compiles; those are not scanned.

## Container images

Versions are the tag recorded in `deploy/manifest.toml` or the compose file; every image is pinned by digest. Licence is that of the main software in the image, from the upstream repo. The images are used unmodified as separate containers.

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| livekit/livekit-server (the default LiveKit server; QUIC mode builds the fork instead) | v1.14.0 | Apache-2.0 | https://github.com/livekit/livekit |
| langfuse/langfuse (web) | 4.79.0 | MIT (except `ee/`, see review list) | https://github.com/langfuse/langfuse |
| langfuse/langfuse-worker | 4.79.0 | MIT (except `ee/`) | https://github.com/langfuse/langfuse |
| clickhouse/clickhouse-server | 26.3.62.3 | Apache-2.0 | https://github.com/ClickHouse/ClickHouse |
| redis (Alpine) | 8.10 | RSAL-2.0 OR SSPL-1.0 OR AGPL-3.0-only (SPDX: `LicenseRef-RSALv2`, `SSPL-1.0`, `AGPL-3.0-only`) | https://github.com/redis/redis |
| cgr.dev/chainguard/postgres | PostgreSQL 18.7 | PostgreSQL | https://github.com/postgres/postgres |
| cgr.dev/chainguard/minio | tag latest on 2026-11-13, MinIO release not recorded | AGPL-3.0-only (upstream) | https://github.com/minio/minio |
| otel/opentelemetry-collector-contrib | 0.159.0 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-collector-contrib |
| prom/prometheus | pinned by digest in deploy/manifest.toml (held) | Apache-2.0 | https://github.com/prometheus/prometheus |
| grafana/grafana | pinned by digest in deploy/manifest.toml (held) | AGPL-3.0-only | https://github.com/grafana/grafana |
| golang (build stage of the LiveKit image) | 1.27.3-alpine3.24 | BSD-3-Clause | https://github.com/golang/go |
| alpine (runtime of the LiveKit image) | 3.24.3 | MIT for the Alpine build scripts; installed packages carry their own licences, not scanned | https://alpinelinux.org |
| python (app, TTS images, models stage) | 3.14-slim-trixie | PSF-2.0 for CPython; Debian packages carry their own licences, not scanned | https://github.com/python/cpython |
| node (console web build stage, not shipped) | 22.22.0-trixie-slim | MIT for Node.js (the Node LICENSE also lists bundled third-party licences); Debian packages not scanned | https://github.com/nodejs/node |
| aquasec/trivy (scanner, not part of the stack) | digest only | Apache-2.0 | https://github.com/aquasecurity/trivy |
| apt packages in the TTS image: `libespeak-ng1`, `espeak-ng-data` | Debian trixie | GPL-3.0-or-later (eSpeak NG upstream is GPL-3.0) | https://github.com/espeak-ng/espeak-ng |
| local builds `synapse-app`, `synapse-tts`, `synapse-livekit` | built here | the sum of the rows above and the Python tables | n/a |

Ollama (the local model runtime on the host, not an image in the stack) is MIT: https://github.com/ollama/ollama.

## Forks and vendored code

Fetched by `scripts/fetch_forks.sh` at the commits in `deploy/manifest.toml`. None is tracked in this repo: all three are checked out under `vendor/`, which is gitignored. Licences read from each checkout's `LICENSE` file.

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| livekit-quic (branch `quic-moq`, built as the LiveKit server; fork of LiveKit server, upstream Apache-2.0, plus `deploy/livekit-quic.patch`) | commit 7026763b228e | Apache-2.0 | https://github.com/iamashraf/livekit-quic (upstream https://github.com/livekit/livekit) |
| moqtransport-quic (branch `hang-interop`, fork of mengelbart/moqtransport) | commit 634caafd348e | MIT (Copyright 2023 Mathis Engelbart) | https://github.com/iamashraf/moqtransport-quic (upstream https://github.com/mengelbart/moqtransport) |
| client-sdk-js (branch `quic-moq`, LiveKit JS SDK fork, `vendor/client-sdk-js`, package `livekit-client` 2.23.0) | commit fc7299740826 | Apache-2.0 | https://github.com/iamashraf/client-sdk-js (upstream https://github.com/livekit/client-sdk-js) |

The LiveKit server `go.mod` also replaces `pion/webrtc`, `pion/dtls` and `pion/ice` with LiveKit forks (`livekit/webrtc-pion`, `livekit/dtls`, `livekit/ice`). Their licences were not checked here.

## Models

Weight licence is shown where it differs from the code licence. Files are fetched into `models/` or the Hugging Face cache and pinned by hash in `deploy/manifest.toml`.

| Name | Version | Licence (SPDX) | Source |
|---|---|---|---|
| Whisper large-v3-turbo, MLX fp16 conversion (default STT, host-native via mlx-audio) | `mlx-community/whisper-large-v3-turbo-asr-fp16`, revision 624c19c9af56 | Weights: MIT upstream (`openai/whisper-large-v3-turbo` card, `license: mit`). The conversion card declares none. | https://huggingface.co/openai/whisper-large-v3-turbo ; https://huggingface.co/mlx-community/whisper-large-v3-turbo-asr-fp16 |
| Parakeet TDT 0.6B v3 (opt-in STT) | revision ed2b7e8c15f9 (mlx-community conversion of `nvidia/parakeet-tdt-0.6b-v3`) | CC-BY-4.0 (both cards) | https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3 |
| Kokoro v1.0 ONNX and `voices-v1.0.bin` (TTS) | kokoro-onnx release model-files-v1.0 | Weights: Apache-2.0 (`hexgrad/Kokoro-82M` card). `kokoro-onnx` code: MIT (its LICENSE and README). | https://github.com/thewh1teagle/kokoro-onnx ; https://huggingface.co/hexgrad/Kokoro-82M |
| Kokoro-82M bf16 MLX (optional host TTS, `STACK_TTS_MLX=1`) | revision a71e4d38b236 | Apache-2.0 (card `license: apache-2.0`; the manifest still says unverified) | https://huggingface.co/mlx-community/Kokoro-82M-bf16 |
| bge-small-en-v1.5 (embeddings, ONNX and tokenizer) | revision 5c38ec7c405e | MIT (card) | https://huggingface.co/BAAI/bge-small-en-v1.5 |
| wespeaker-voxceleb-resnet34-LM (voiceprint) | revision f0c48c298fd8 | Weights: CC-BY-4.0 (card). WeSpeaker code: Apache-2.0 (its LICENSE). | https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM ; https://github.com/wenet-e2e/wespeaker |
| Silero VAD (`silero_vad.onnx` bundled in `livekit-plugins-silero` 1.8.11) | as bundled | MIT (upstream `snakers4/silero-vad` LICENSE). The bundled file was not hash-compared to upstream. | https://github.com/snakers4/silero-vad |
| LiveKit end-of-turn detector (inside `livekit-local-inference` 0.2.7; `livekit/turn-detector` card, base `Qwen/Qwen2.5-0.5B-Instruct`) | as bundled | LiveKit Model Licence (custom, see review list) | https://huggingface.co/livekit/turn-detector |
| spaCy `en_core_web_sm` (misaki text front end) | 3.8.0 | MIT per `deploy/manifest.toml`; not independently verified | https://github.com/explosion/spacy-models |
| Ollama `qwen3:1.7b`, `qwen3:4b` (local profile) | tags in `deploy/local-models.toml` | Apache-2.0 (`Qwen/Qwen3-1.7B` and `Qwen3-4B` cards). Not shipped. | https://huggingface.co/Qwen/Qwen3-1.7B |
| Ollama `llama3.1:8b` (local profile voice role) | tag in `deploy/local-models.toml` | Llama 3.1 Community Licence (custom, see review list). Not shipped. | https://huggingface.co/meta-llama/Llama-3.1-8B-Instruct |
| Ollama `gpt-oss:20b` (local profile builder and judge) | tag in `deploy/local-models.toml` | Apache-2.0 (`openai/gpt-oss-20b` card). Not shipped. | https://huggingface.co/openai/gpt-oss-20b |
| Claude `claude-haiku-5-5`, `claude-sonnet-5-5` (cloud profile, `deploy/providers.toml`) | API models | No weights. Used under the Anthropic API terms. | https://www.anthropic.com/legal |
