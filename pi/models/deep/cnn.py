"""Small 2D CNN over (time, subcarrier) amplitude.

Global pooling over the subcarrier axis makes the network independent of the
subcarrier count, so weights trained on WiFall (52) can be fine-tuned on
ESP32-C5 HE20 data (245) without changing the model.

Plugs into pi.eval.evaluate.cross_validate (fit / predict).
"""
from __future__ import annotations

import warnings
from dataclasses import asdict, dataclass

import numpy as np
import torch
from torch import nn


@dataclass(frozen=True)
class CnnConfig:
    time_pool: int = 4  # average this many samples first (100 Hz -> 25 Hz), about 4x faster to train
    epochs: int = 40
    batch_size: int = 64
    lr: float = 1e-3
    weight_decay: float = 1e-4
    channels: tuple[int, ...] = (16, 32, 32)
    dropout: float = 0.3
    balance_classes: bool = True  # weight the loss so rare labels count as much as common ones
    seed: int = 0


def preprocess(x: np.ndarray, time_pool: int = 1) -> np.ndarray:
    """complex (n, T, S) -> float32 (n, 1, T // time_pool, S): amplitude relative
    to the window's mean level (AGC), minus each subcarrier's mean over time, so
    the network sees change rather than absolute level. Dead subcarriers become 0."""
    amp = np.abs(x).astype(np.float32)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        level = np.nanmean(amp, axis=(1, 2), keepdims=True)
        rel = amp / level
        rel = rel - np.nanmean(rel, axis=1, keepdims=True)
    rel = np.nan_to_num(rel)
    if time_pool > 1:
        n, t, sub = rel.shape
        t -= t % time_pool
        rel = rel[:, :t].reshape(n, t // time_pool, time_pool, sub).mean(axis=2)
    return rel[:, None]


class Net(nn.Module):
    def __init__(self, n_classes: int, channels=(16, 32, 64), dropout: float = 0.3):
        super().__init__()
        layers, c_in = [], 1
        for c in channels:
            layers += [
                nn.Conv2d(c_in, c, kernel_size=(7, 3), padding=(3, 1)),
                nn.BatchNorm2d(c),
                nn.ReLU(),
                nn.MaxPool2d((2, 1)),  # pool time only; subcarriers are pooled globally below
            ]
            c_in = c
        self.features = nn.Sequential(*layers)
        self.head = nn.Sequential(nn.Dropout(dropout), nn.Linear(c_in * 2, n_classes))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = self.features(x).flatten(2)  # (n, C, T' * S)
        return self.head(torch.cat([h.mean(dim=2), h.amax(dim=2)], dim=1))


class CnnClassifier:
    def __init__(self, cfg: CnnConfig = CnnConfig()):
        self.cfg = cfg
        self.net: Net | None = None
        self.classes: np.ndarray | None = None
        self.history: list[float] = []  # mean training loss per epoch

    def fit(self, x: np.ndarray, y: np.ndarray) -> "CnnClassifier":
        cfg = self.cfg
        torch.manual_seed(cfg.seed)
        rng = np.random.default_rng(cfg.seed)
        self.classes, yi = np.unique(y, return_inverse=True)
        xt = torch.from_numpy(preprocess(x, cfg.time_pool))
        yt = torch.from_numpy(yi.astype(np.int64))

        self.net = Net(len(self.classes), cfg.channels, cfg.dropout)
        weight = None
        if cfg.balance_classes:
            counts = np.bincount(yi, minlength=len(self.classes))
            weight = torch.tensor(len(yi) / (len(counts) * counts), dtype=torch.float32)
        loss_fn = nn.CrossEntropyLoss(weight=weight)
        opt = torch.optim.AdamW(self.net.parameters(), lr=cfg.lr, weight_decay=cfg.weight_decay)

        self.net.train()
        for _ in range(cfg.epochs):
            order = rng.permutation(len(yt))
            total = 0.0
            for s in range(0, len(order), cfg.batch_size):
                idx = torch.from_numpy(order[s:s + cfg.batch_size])
                if len(idx) < 2:  # BatchNorm needs more than one sample
                    continue
                opt.zero_grad()
                loss = loss_fn(self.net(xt[idx]), yt[idx])
                loss.backward()
                opt.step()
                total += loss.item() * len(idx)
            self.history.append(total / len(order))
        return self

    @torch.no_grad()
    def predict_proba(self, x: np.ndarray) -> np.ndarray:
        if self.net is None:
            raise RuntimeError("fit first")
        self.net.eval()
        xt = torch.from_numpy(preprocess(x, self.cfg.time_pool))
        out = [torch.softmax(self.net(xt[s:s + 256]), dim=1) for s in range(0, len(xt), 256)]
        return torch.cat(out).numpy()

    def predict(self, x: np.ndarray) -> np.ndarray:
        return self.classes[self.predict_proba(x).argmax(axis=1)]

    def save(self, path) -> None:
        """Weights + classes + config in one file (torch.save of plain data, no pickled code)."""
        if self.net is None:
            raise RuntimeError("fit first")
        torch.save({"cfg": asdict(self.cfg), "classes": self.classes.tolist(),
                    "state": self.net.state_dict()}, path)

    @classmethod
    def load(cls, path) -> "CnnClassifier":
        d = torch.load(path, weights_only=True)
        cfg = d["cfg"]
        cfg["channels"] = tuple(cfg["channels"])
        model = cls(CnnConfig(**cfg))
        model.classes = np.array(d["classes"])
        model.net = Net(len(model.classes), model.cfg.channels, model.cfg.dropout)
        model.net.load_state_dict(d["state"])
        model.net.eval()
        return model
