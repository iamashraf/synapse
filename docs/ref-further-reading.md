# Further reading

The ideas and tools Synapse leans on. Back to the [README](../README.md).

| Concept | One line | Source |
|---|---|---|
| LangGraph | Library for stateful agent graphs with checkpoints | [docs](https://docs.langchain.com/oss/python/langgraph/overview) |
| Interrupts | LangGraph pauses a graph to wait for input or a person | [docs](https://docs.langchain.com/oss/python/langgraph/interrupts) |
| Model Context Protocol | Standard protocol for models to call tools and data | [spec](https://modelcontextprotocol.io/specification/latest) |
| OpenTelemetry | Vendor-neutral traces, metrics and logs | [docs](https://opentelemetry.io/docs/) |
| GenAI semantic conventions | OpenTelemetry attribute names for model calls | [repo](https://github.com/open-telemetry/semantic-conventions-genai) |
| Langfuse | Open source tracing and evals for LLM apps | [docs](https://langfuse.com/docs/observability/overview) |
| Retrieval-augmented generation | Ground model answers in retrieved documents | [Lewis et al. 2020](https://arxiv.org/abs/2005.11401) |
| BGE embeddings | Small English text embedding model | [model card](https://huggingface.co/BAAI/bge-small-en-v1.5) |
| Mem0 | Memory layer that stores facts for agents | [docs](https://docs.mem0.ai/) |
| Qdrant | Vector database, used here in local mode | [docs](https://qdrant.tech/documentation/) |
| Prompt caching | Reuse a cached prompt prefix across calls | [Claude docs](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| Ollama | Runs open-weight models on a local machine | [docs](https://docs.ollama.com/) |
| OWASP LLM Top 10 | Common security risks in LLM apps, such as prompt injection | [OWASP](https://genai.owasp.org/llm-top-10/) |
| NIST AI RMF | Framework to govern, map, measure and manage AI risk | [NIST AI 100-1](https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-ai-rmf-10) |
| NIST GenAI profile | AI RMF profile for generative AI risks | [NIST AI 600-1](https://doi.org/10.6028/NIST.AI.600-1) |
| Adversarial ML taxonomy | NIST terms for attacks on AI systems, the basis for red teaming | [NIST AI 100-2](https://csrc.nist.gov/pubs/ai/100/2/e2025/final) |
| mTLS | Both sides of a TLS connection prove identity with certificates | [RFC 8446](https://www.rfc-editor.org/rfc/rfc8446) |
| Compose | File format for multi-container stacks | [spec](https://compose-spec.io/) |
| LiveKit Agents | Framework for real-time agents that join media rooms | [docs](https://docs.livekit.io/agents/) |
| WebRTC | Browser standard for real-time audio and video | [W3C](https://www.w3.org/TR/webrtc/) |
| QUIC | UDP transport with built-in TLS and streams | [RFC 9000](https://www.rfc-editor.org/rfc/rfc9000) |
| WebTransport | Browser API for QUIC streams and datagrams | [W3C](https://www.w3.org/TR/webtransport/) |
| Media over QUIC | IETF draft for media delivery over QUIC | [IETF draft](https://datatracker.ietf.org/doc/draft-ietf-moq-transport/) |
| Whisper | Speech recognition model | [paper](https://arxiv.org/abs/2212.04356) |
| Kokoro | Small text-to-speech model | [model card](https://huggingface.co/hexgrad/Kokoro-82M) |
| Silero VAD | Voice activity detector | [repo](https://github.com/snakers4/silero-vad) |
| WeSpeaker | Speaker embedding toolkit, used for voiceprints | [paper](https://arxiv.org/abs/2210.17016) |
