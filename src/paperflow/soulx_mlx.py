"""Local MLX acoustic token generation using original SoulX Qwen3 weights."""

import json
from pathlib import Path

import mlx.core as mx
import numpy as np
from mlx_lm.models.cache import make_prompt_cache
from mlx_lm.models.qwen3 import Model, ModelArgs
from soulxpodcast.config import Config
from transformers import AutoTokenizer


class Metal:
    def __init__(self, model, **kwargs):
        self.config = Config(
            model=model,
            **{
                k: v
                for k, v in kwargs.items()
                if k in Config.__dataclass_fields__
                and Config.__dataclass_fields__[k].init
            },
        )
        self.tokenizer = AutoTokenizer.from_pretrained(model, local_files_only=True)
        self.device = "mlx"
        p = Path(model)
        self.model = Model(
            ModelArgs.from_dict(json.loads((p / "config.json").read_text()))
        )
        w = {}
        for f in sorted(p.glob("*.safetensors")):
            w.update(mx.load(str(f)))
        if not mx.array_equal(
            w.pop("lm_head.weight"), w["model.embed_tokens.weight"]
        ).item():
            raise ValueError("Expected tied SoulX weights")
        self.model.load_weights(list(w.items()), strict=True)
        self.model.eval()
        mx.eval(self.model.parameters())
        self.offset = self.config.hf_config.speech_token_offset
        self.eos = self.config.hf_config.eos_token_id
        e = self.model.model.embed_tokens.weight
        self.head = mx.concatenate([e[self.offset :], e[self.eos : self.eos + 1]])
        self.cached = None
        self.rng = np.random.default_rng(7)

    def generate(self, prompt, sampling_param, past_key_values=None):
        if (
            self.cached is None
            or self.cached is not past_key_values
            or self.seen != prompt[: len(self.seen)]
        ):
            self.cached = past_key_values
            self.cache = make_prompt_cache(self.model)
            self.seen = []
        new = prompt[len(self.seen) :]
        if not new:
            raise ValueError("Missing SoulX input")
        prev = list(prompt)
        gen = []
        param = sampling_param
        for _ in range(param.max_tokens):
            h = self.model.model(mx.array([new]), cache=self.cache)
            raw = np.array((h[0, -1:] @ self.head.T)[0].astype(mx.float32))
            if not np.isfinite(raw).all():
                raise ValueError("non-finite token logits")
            z = raw.copy()
            if gen:
                idx = np.unique(gen)
                z[idx] = np.where(
                    z[idx] < 0,
                    z[idx] * param.repetition_penalty,
                    z[idx] / param.repetition_penalty,
                )
            if len(gen) < param.min_tokens:
                z[-1] = -np.inf
            ids = np.argpartition(-z, param.top_k)[: param.top_k]
            ids = ids[np.argsort(-z[ids])]
            wt = np.exp((z[ids] - z[ids[0]]) / param.temperature).astype(np.float64)
            wt /= wt.sum()
            wt[np.cumsum(wt) - wt > param.top_p] = 0.0
            wt /= wt.sum()
            candidate = int(self.rng.choice(ids, p=wt))
            if (
                param.use_ras
                and prev[-param.win_size :].count(candidate + self.offset) + 1
                >= param.win_size * param.tau_r
            ):
                prob = np.exp(raw - raw.max()).astype(np.float64)
                if len(gen) < param.min_tokens:
                    prob[-1] = 0
                candidate = int(self.rng.choice(len(raw), p=prob / prob.sum()))
            if candidate == len(z) - 1:
                break
            gen.append(candidate)
            new = [candidate + self.offset]
            prev.extend(new)
        else:
            raise ValueError("no speech EOS")
        self.seen = prev
        return {"token_ids": [t + self.offset for t in gen] + [self.eos]}
