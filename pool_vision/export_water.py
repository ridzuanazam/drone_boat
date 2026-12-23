"""Rebuild WaterNet on a desktop. The Pi uses only the exported ONNX."""

from pathlib import Path
import argparse
import numpy as np
import onnxruntime as ort
from PIL import Image
import torch
from torch import nn
from torch.nn import functional as F
from torchvision.models import mobilenet_v3_small

SIZE = (256, 256)


class WaterNet(nn.Module):
    """Input: Bx3x256x256 RGB floats in [0,1]. Output: one water logit per pixel."""

    def __init__(self):
        super().__init__()
        weights = None
        self.encoder = (
            mobilenet_v3_small(weights=weights).features[:12].requires_grad_(False)
        )
        self.register_buffer(
            "mean", torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
        )
        self.register_buffer(
            "std", torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)
        )
        self.decoder = nn.ModuleList(
            [
                nn.Sequential(
                    nn.Conv2d(cin, cout, 3, padding=1, bias=False),
                    nn.BatchNorm2d(cout),
                    nn.ReLU(inplace=True),
                )
                for cin, cout in [
                    (96 + 48, 48),
                    (48 + 24, 32),
                    (32 + 16, 24),
                    (24 + 16, 16),
                ]
            ]
        )
        self.head = nn.Conv2d(16, 1, 1)

    def encode(self, x):
        x = (x - self.mean) / self.std
        features = []
        for i, layer in enumerate(self.encoder):
            x = layer(x)
            if i in (0, 1, 3, 8, 11):
                features.append(x)
        return features

    def decode(self, features):
        x = features[-1]
        for block, skip in zip(self.decoder, reversed(features[:-1]), strict=True):
            x = F.interpolate(x, skip.shape[-2:], mode="bilinear", align_corners=False)
            x = block(torch.cat((x, skip), dim=1))
        return F.interpolate(self.head(x), SIZE, mode="bilinear", align_corners=False)

    def forward(self, x):
        return self.decode(self.encode(x))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("checkpoint", type=Path)
    p.add_argument("frames", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    images = sorted(args.frames.rglob("*.jpg"))
    if args.output.exists() or not images:
        p.error("Need extracted JPGs and a new destination")
    torch.set_num_threads(2)
    net = WaterNet()
    net.load_state_dict(
        torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    )
    net.eval()
    torch.onnx.export(
        net,
        torch.zeros(1, 3, *SIZE),
        str(args.output),
        opset_version=17,
        input_names=["rgb"],
        output_names=["logits"],
        dynamo=False,
    )
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(
        str(args.output), opts, providers=["CPUExecutionProvider"]
    )
    changed = total = 0
    peak = 0.0
    with torch.inference_mode():
        for path in images:
            with Image.open(path) as im:
                rgb = im.convert("RGB").resize(SIZE, Image.Resampling.BILINEAR)
                x = np.asarray(rgb, dtype=np.float32).transpose(2, 0, 1)[None] / 255
            ref = net(torch.from_numpy(x)).numpy()
            pred = sess.run(["logits"], {"rgb": x})[0]
            if not np.isfinite(pred).all() or not np.allclose(
                ref, pred, atol=0.001, rtol=0.0001
            ):
                raise RuntimeError(f"Reject export: logit mismatch on {path}")
            changed += int(np.count_nonzero((ref >= 0) != (pred >= 0)))
            total += pred.size
            peak = max(peak, float(abs(ref - pred).max()))
    print(
        len(images), "frames", changed, "of", total, "changed; peak logit delta", peak
    )
