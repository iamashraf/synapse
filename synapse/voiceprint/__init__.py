"""Speaker verification by voiceprint. Imports nothing heavy: the call-state service imports these constants.

Model: WeSpeaker ResNet34-LM (voxceleb_resnet34_LM.onnx), (c) the WeSpeaker authors, https://github.com/wenet-e2e/wespeaker,
licensed CC-BY-4.0 (model card). Used unmodified. WeSpeaker code is Apache-2.0.
"""
EMBEDDING_DIM = 256
MIN_PROBE_SECONDS = 1.5
MAX_PROBE_SECONDS = 8.0
