# Model attributions

Models Synapse uses that ask for credit. The fetch records (source, revision, hash) are in `deploy/manifest.toml`.

| Model | Author | Licence | Use |
|---|---|---|---|
| Parakeet TDT 0.6B v3 (`mlx-community/parakeet-tdt-0.6b-v3`, an MLX conversion of `nvidia/parakeet-tdt-0.6b-v3`) | NVIDIA, converted by the mlx-community | [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) | Opt-in speech-to-text trial. Whisper is the default. The weights are unchanged by Synapse. |
| WeSpeaker ResNet34-LM (`Wespeaker/wespeaker-voxceleb-resnet34-LM`) | WeSpeaker project (wenet-e2e) | Weights [CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/) ([card](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM)); code [Apache-2.0](https://github.com/wenet-e2e/wespeaker/blob/master/LICENSE) | Voiceprint embeddings. The weights are unchanged by Synapse. |
| Kokoro-82M (`kokoro-v1.0.onnx`, `voices-v1.0.bin` from [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx); `mlx-community/Kokoro-82M-bf16` for `STACK_TTS_MLX=1`) | hexgrad; ONNX packaging by thewh1teagle, MLX conversion by the mlx-community | Weights [Apache-2.0](https://huggingface.co/hexgrad/Kokoro-82M); kokoro-onnx code MIT | Text-to-speech. The weights are unchanged by Synapse. The two `synapse/workers/audio/tts_down*.wav` files are Kokoro output. |
| bge-small-en-v1.5 (`BAAI/bge-small-en-v1.5`) | BAAI | [MIT](https://huggingface.co/BAAI/bge-small-en-v1.5) | Memory embeddings and the knowledge token count, run with ONNX on CPU. The weights are unchanged by Synapse. |
| Whisper large-v3-turbo (`mlx-community/whisper-large-v3-turbo-asr-fp16`, an MLX conversion of `openai/whisper-large-v3-turbo`) | OpenAI, converted by the mlx-community | Upstream [MIT](https://huggingface.co/openai/whisper-large-v3-turbo); the [conversion card](https://huggingface.co/mlx-community/whisper-large-v3-turbo-asr-fp16) declares none | Default speech-to-text, on the host. The weights are unchanged by Synapse. |
| spaCy `en_core_web_sm` 3.8.0 | Explosion | MIT ([release](https://github.com/explosion/spacy-models/releases/tag/en_core_web_sm-3.8.0)) | Kokoro's text front end (misaki), only with `STACK_TTS_MLX=1`. Unchanged. |
