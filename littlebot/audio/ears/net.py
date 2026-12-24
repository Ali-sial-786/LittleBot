"""The small recurrent networks behind LittleBot's hearing, run with numpy.

Two layers of gated recurrent units (GRU) are enough to follow a voice through an echo, and small enough that
one 10 ms step costs a fraction of a millisecond on a Raspberry Pi, so neither PyTorch nor ONNX is needed on
the robot. The weights (trained with PyTorch, see docs/EARS.md) are ``*.npz`` files next to this module.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent


def sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))


class Weights(dict):
    """The arrays of one ``.npz`` file as float32 (they are stored as float16)."""

    @classmethod
    def load(cls, name: str | Path) -> Weights:
        path = Path(name)
        if not path.is_absolute():
            path = HERE / path
        with np.load(path, allow_pickle=False) as f:
            return cls({k: np.ascontiguousarray(f[k], dtype=np.float32) for k in f.files})


class Gru:
    """One GRU layer (PyTorch's equations), one step at a time."""

    def __init__(self, w: Weights, name: str) -> None:
        self._in = w[f"{name}.weight_ih_l0"]
        self._rec = w[f"{name}.weight_hh_l0"]
        self._bias_in = w[f"{name}.bias_ih_l0"]
        self._bias_rec = w[f"{name}.bias_hh_l0"]
        self.size = n = self._rec.shape[1]
        self._r, self._z, self._n = slice(0, n), slice(n, 2 * n), slice(2 * n, 3 * n)
        self.state = np.zeros(n, dtype=np.float32)

    def reset(self) -> None:
        self.state = np.zeros(self.size, dtype=np.float32)

    def step(self, x: np.ndarray) -> np.ndarray:
        a = self._in @ x + self._bias_in
        b = self._rec @ self.state + self._bias_rec
        gates = sigmoid(a[: 2 * self.size] + b[: 2 * self.size])
        new = np.tanh(a[self._n] + gates[self._r] * b[self._n])
        keep = gates[self._z]
        self.state = (1.0 - keep) * new + keep * self.state
        return self.state


class Lstm:
    """One LSTM layer (PyTorch's equations), one step at a time."""

    def __init__(self, w: Weights, name: str) -> None:
        into, back = w[f"{name}.weight_ih_l0"], w[f"{name}.weight_hh_l0"]
        self.size = n = back.shape[1]
        order = np.r_[0:2 * n, 3 * n:4 * n, 2 * n:3 * n]  # the three gates (in, forget, out) first, then what is new
        self._w = np.ascontiguousarray(np.hstack([into, back])[order])
        self._b = (w[f"{name}.bias_ih_l0"] + w[f"{name}.bias_hh_l0"])[order]
        self.reset()

    def reset(self) -> None:
        self.state = (np.zeros(self.size, dtype=np.float32), np.zeros(self.size, dtype=np.float32))  # (out, cell)

    def step(self, x: np.ndarray) -> np.ndarray:
        n = self.size
        out, cell = self.state
        z = self._w @ np.concatenate([x, out]) + self._b
        gates = sigmoid(z[:3 * n])
        cell = gates[n:2 * n] * cell + gates[:n] * np.tanh(z[3 * n:])
        out = gates[2 * n:] * np.tanh(cell)
        self.state = (out, cell)
        return out


class ListeningNet:
    """``step(features) -> (gain per band 0..1, how likely a person is talking 0..1)``."""

    def __init__(self, weights: Weights | None = None) -> None:
        w = weights if weights is not None else Weights.load("listen.npz")
        self._mean, self._scale = w["mean"], 1.0 / w["std"]
        self._w, self._b = w["inp.weight"], w["inp.bias"]
        self._first, self._second = Gru(w, "g1"), Gru(w, "g2")
        self._gain, self._gain_b = w["gain.weight"], w["gain.bias"]
        self._talk, self._talk_b = w["talk.weight"][0], float(w["talk.bias"][0])

    def reset(self) -> None:
        self._first.reset()
        self._second.reset()

    def step(self, features: np.ndarray) -> tuple[np.ndarray, float]:
        x = np.tanh(self._w @ ((features - self._mean) * self._scale) + self._b)
        a = self._first.step(x)
        b = self._second.step(a)
        ab = np.concatenate([a, b])
        gain = sigmoid(self._gain @ np.concatenate([x, ab]) + self._gain_b)
        talk = float(self._talk @ ab) + self._talk_b
        return gain, float(1.0 / (1.0 + np.exp(-max(-30.0, min(30.0, talk)))))
