# Model and runtime notices

Project code in this repository is reserved for 2026-2 Capstone Design Team 5 academic submission (All Rights Reserved). These notices preserve the third-party model provenance without altering upstream model licenses.

- pyannote/segmentation-3.0: MIT, Copyright (c) 2022 CNRS. The pinned Torch inference weights are converted from the previously acquired csukuangfj/sherpa-onnx-pyannote-segmentation-3-0 ONNX artifact. The source and converted hashes are in assets-manifest.json. Original license: [pyannote-segmentation-3.0.LICENSE](third_party_licenses/pyannote-segmentation-3.0.LICENSE).
- openai/whisper-large-v3-turbo: MIT, Copyright (c) 2022 OpenAI. Revision and file hashes are in assets-manifest.json. Original upstream text: [whisper-large-v3-turbo.LICENSE](third_party_licenses/whisper-large-v3-turbo.LICENSE). Upstream: https://github.com/openai/whisper/blob/main/LICENSE .

Python dependencies retain their own licenses and original distribution notices. Python, model weights, CUDA wheels, FFmpeg and FFprobe binaries are not committed here. If a product bundles those components, preserve and review the notices for the exact distributed artifacts.

The explicit setup process downloads pinned model files from the sources recorded in assets-manifest.json. The setup-only converter uses ONNX 1.20.1, protobuf and ml_dtypes in an isolated .cache/conversion-deps directory; their original wheel licenses remain there. These tools are not dependencies of the transcription runtime. Both model licenses are copied beside prepared model assets.
