"""Local MLX acoustic token generation using original SoulX Qwen3 weights."""

import json
from pathlib import Path


def sample_token(rng, ids, weights, raw, previous, offset, eos, param, allow_eos):
    """Use the upstream HF RAS probe only to choose a distribution."""
    if param.use_ras:
        probe = int(rng.choice(ids, p=weights))
        token = eos if probe == len(raw) - 1 else probe + offset
        repeats = previous[-param.win_size :].count(token) + 1
        if repeats >= param.win_size * param.tau_r:
            import numpy as np

            # Keep EOS masked even when falling back to unfiltered logits.
            logits = raw if allow_eos else raw[:-1]
            prob = np.exp(logits.astype(np.float64) - logits.max())
            return int(rng.choice(len(logits), p=prob / prob.sum()))
    return int(rng.choice(ids, p=weights))


class Metal:
    def __init__(self, model, **kwargs):
        import mlx.core as mx
        import numpy as np
        from mlx_lm.models.qwen3 import Model, ModelArgs
        from soulxpodcast.config import Config
        from transformers import AutoTokenizer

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
        import mlx.core as mx
        import numpy as np
        from mlx_lm.models.cache import make_prompt_cache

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
            candidate = sample_token(
                self.rng,
                ids,
                wt,
                raw,
                prev,
                self.offset,
                self.eos,
                param,
                len(gen) >= param.min_tokens,
            )
            if candidate == len(z) - 1:
                break
            gen.append(candidate)
            new = [candidate + self.offset]
            prev.extend(new)
        else:
            raise ValueError("no speech EOS")
        self.seen = prev
        return {"token_ids": [t + self.offset for t in gen] + [self.eos]}
