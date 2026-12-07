"""Torch-only FP32 inference for the pinned pyannote segmentation-3.0 graph.

Frozen Sinc filters and affine/LSTM weights originate from the existing ONNX
artifact. The model's MIT license is distributed beside its weights.
"""

from torch import nn
from torch.nn import functional as F


class Segmentation(nn.Module):
    def __init__(self):
        super().__init__()
        self.wav_norm = nn.InstanceNorm1d(1, affine=True)
        self.convs = nn.ModuleList([
            nn.Conv1d(1, 80, 251, stride=10, bias=False),
            nn.Conv1d(80, 60, 5), nn.Conv1d(60, 60, 5)])
        self.norms = nn.ModuleList([nn.InstanceNorm1d(n, affine=True) for n in (80, 60, 60)])
        self.lstm = nn.LSTM(60, 128, num_layers=4, bidirectional=True, batch_first=True)
        self.linear = nn.ModuleList([nn.Linear(256, 128), nn.Linear(128, 128)])
        self.classifier = nn.Linear(128, 7)

    def forward(self, x):
        x = self.wav_norm(x)
        for index, (conv, norm) in enumerate(zip(self.convs, self.norms)):
            x = conv(x)
            if index == 0:
                x = x.abs()
            x = F.leaky_relu(norm(F.max_pool1d(x, 3)), negative_slope=0.01)
        x, _ = self.lstm(x.transpose(1, 2))
        for linear in self.linear:
            x = F.leaky_relu(linear(x), negative_slope=0.01)
        return F.log_softmax(self.classifier(x), dim=-1)
