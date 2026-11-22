"""Convert the pinned segmentation ONNX to the exact validated Torch artifact.

ONNX/protobuf/ml_dtypes are setup-only dependencies supplied with --deps-dir.
No ONNX Runtime, pyannote.audio or original gated checkpoint is required.
"""
import argparse
import json
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from assets_common import publish, sha256, verify_file


def check(condition, message):
    if not condition:
        raise ValueError(message)


def convert(source, destination, manifest, deps_dir=None):
    source, destination = Path(source), Path(destination)
    spec = manifest["sources"]["vad"]
    expected = manifest["files"][spec["runtime_file"]]
    verify_file(source, {"bytes": spec["onnx_bytes"], "sha256": spec["onnx_sha256"]})
    if destination.exists():
        verify_file(destination, expected)
        return "reused"
    if deps_dir:
        sys.path.insert(0, str(Path(deps_dir).resolve(strict=True)))
    import numpy as np
    import onnx
    from onnx import numpy_helper
    import torch
    # Prefer this checkout's architecture, even when another version is installed.
    sys.path.insert(0, str(ROOT))
    from transcription_pipeline.vad_model import Segmentation
    check(torch.__version__.split("+", 1)[0] == "2.11.0", "Conversion requires Torch 2.11.0.")
    check(onnx.__version__ == "1.20.1", "Conversion requires ONNX 1.20.1.")
    graph = onnx.load(str(source))
    onnx.checker.check_model(graph)
    weights = {t.name: numpy_helper.to_array(t) for t in graph.graph.initializer}
    nodes = {n.name: n for n in graph.graph.node}
    model = Segmentation()
    state = model.state_dict()
    assigned = set()

    def assign(key, data):
        # Preserve the original tensor strides as well as values for the pinned
        # Torch serialization. In particular, transposed linear weights use K order.
        tensor = torch.from_numpy(np.array(data, copy=True))
        check(state[key].shape == tensor.shape, f"Unexpected shape: {key}")
        state[key] = tensor
        assigned.add(key)

    def affine(prefix, name):
        node = nodes[name]
        assign(prefix + ".weight", weights[node.input[1]])
        assign(prefix + ".bias", weights[node.input[2]])

    affine("wav_norm", "/sincnet/wav_norm1d/InstanceNormalization")
    assign("convs.0.weight", weights["/sincnet/conv1d.0/Concat_2_output_0"])
    for i in (1, 2):
        affine(f"convs.{i}", f"/sincnet/conv1d.{i}/Conv")
    for i in range(3):
        affine(f"norms.{i}", f"/sincnet/norm1d.{i}/InstanceNormalization")

    def reorder(array):
        return np.concatenate([np.split(array, 4)[i] for i in (0, 2, 3, 1)])

    recurrent = [n for n in graph.graph.node if n.op_type == "LSTM"]
    check(len(recurrent) == 4, "Expected four bidirectional LSTM layers.")
    for layer, node in enumerate(recurrent):
        attrs = {a.name: onnx.helper.get_attribute_value(a) for a in node.attribute}
        check(attrs == {"input_forget": 0, "direction": b"bidirectional", "hidden_size": 128}, "Unsupported LSTM attributes.")
        w, r, b = [weights[node.input[i]] for i in (1, 2, 3)]
        for direction in range(2):
            suffix = f"_l{layer}" + ("_reverse" if direction else "")
            assign("lstm.weight_ih" + suffix, reorder(w[direction]))
            assign("lstm.weight_hh" + suffix, reorder(r[direction]))
            bi, bh = np.split(b[direction], 2)
            assign("lstm.bias_ih" + suffix, reorder(bi))
            assign("lstm.bias_hh" + suffix, reorder(bh))
    for prefix, name in [("linear.0", "/linear.0"), ("linear.1", "/linear.1"), ("classifier", "/classifier")]:
        assign(prefix + ".weight", weights[nodes[name + "/MatMul"].input[1]].T)
        bias = next(weights[k] for k in nodes[name + "/Add"].input if k in weights)
        assign(prefix + ".bias", bias)
    check(assigned == set(state), "Not all model state keys were assigned.")
    model.load_state_dict(state, strict=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".vad-convert-", dir=destination.parent) as folder:
        # Torch's ZIP archive prefix includes the file stem. Keep it deterministic.
        temporary = Path(folder) / "model.pt"
        torch.save(state, temporary)
        publish(temporary, destination, expected)
    return "converted"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--onnx-path", required=True, type=Path)
    parser.add_argument("--output-path", required=True, type=Path)
    parser.add_argument("--deps-dir", type=Path)
    args = parser.parse_args()
    try:
        manifest = json.loads((ROOT / "assets-manifest.json").read_text(encoding="utf-8"))
        result = convert(args.onnx_path, args.output_path, manifest, args.deps_dir)
        print(json.dumps({"status": result, "sha256": sha256(args.output_path)}))
        return 0
    except Exception as error:
        print(f"VAD_CONVERSION_FAILED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
