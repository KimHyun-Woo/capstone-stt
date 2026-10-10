"""Bounded word completion using raw Whisper probabilities."""
from collections import defaultdict
import math
import re

import torch


def parse_partial(data, fixed_left):
    """Preserve bytes before the word; incomplete UTF-8 stays active."""
    if len(data) < len(fixed_left):
        return ("partial", None) if fixed_left.startswith(data) else ("invalid", None)
    if not data.startswith(fixed_left):
        return "invalid", None
    remaining = data[len(fixed_left):]
    incomplete = False
    try:
        text = remaining.decode("utf-8")
    except UnicodeDecodeError as error:
        if error.reason != "unexpected end of data":
            return "invalid", None
        text = remaining[:error.start].decode("utf-8")
        incomplete = True
    boundary = re.search(r"\s", text)
    if boundary:
        return ("complete", text[:boundary.start()]) if boundary.start() else ("invalid", None)
    return ("partial", None) if incomplete or not text else ("open", text)


class WordCompleter:
    def __init__(self, model, device, pieces, eos, beam=8, topk=30, max_tokens=24):
        self.model, self.device, self.pieces, self.eos = model, device, pieces, eos
        self.beam, self.topk, self.max_tokens = beam, topk, max_tokens
        boundary = []
        for tid, data in enumerate(pieces):
            first = data.decode("utf-8", errors="ignore")[:1]
            if first and first.isspace() and data.startswith(first.encode("utf-8")):
                boundary.append(tid)
        self.boundary_ids = torch.tensor(boundary + [eos], device=device)
        self.boundary_set = set(boundary)

    def next_logits(self, encoder, input_ids, cache=None):
        out = self.model.model.decoder(input_ids=input_ids,
            encoder_hidden_states=encoder.expand(len(input_ids), -1, -1),
            past_key_values=cache, use_cache=True)
        logp = self.model.proj_out(out.last_hidden_state[:, -1]).float().log_softmax(-1)
        if not torch.isfinite(logp).all():
            raise ValueError("Nonfinite word-completion probabilities")
        return logp, out.past_key_values

    @torch.inference_mode()
    def complete(self, encoder, prefix_ids, fixed_left, original_ids, original_word, top_n):
        logp, cache = self.next_logits(encoder, torch.tensor([prefix_ids], device=self.device))
        active = [{"ids": [], "data": b"", "logp": 0.}]
        masses = defaultdict(float)
        for depth in range(self.max_tokens + 1):
            next_active = []
            # Sum all whitespace-starting tokens and EOS; don't score a specific next word.
            boundary_lp = torch.logsumexp(logp[:, self.boundary_ids], dim=-1).cpu().tolist()
            values, indices = logp[:, :self.eos].topk(self.topk, dim=-1)
            for parent, state in enumerate(active):
                status, word = parse_partial(state["data"], fixed_left)
                if status == "open":
                    masses[word] += math.exp(state["logp"] + boundary_lp[parent])
                if depth == self.max_tokens:
                    continue
                choices = dict(zip(indices[parent].tolist(), values[parent].tolist()))
                # Keep the observed token path even outside the raw top-k / beam.
                if state["ids"] == original_ids[:depth] and depth < len(original_ids):
                    tid = original_ids[depth]
                    choices[tid] = float(logp[parent, tid])
                for tid, lp in choices.items():
                    if status == "open" and tid in self.boundary_set:
                        continue
                    data = state["data"] + self.pieces[tid]
                    kind, text = parse_partial(data, fixed_left)
                    newlp = state["logp"] + lp
                    ids = state["ids"] + [tid]
                    if kind == "complete":
                        masses[text] += math.exp(newlp)
                    elif kind in ("open", "partial"):
                        next_active.append({"ids": ids, "data": data, "logp": newlp, "parent": parent})
            if not next_active:
                break
            next_active.sort(key=lambda s: (-s["logp"], s["ids"]))
            kept = next_active[:self.beam]
            original = next((s for s in next_active if s["ids"] == original_ids[:depth + 1]), None)
            if original is not None and original not in kept:
                kept.append(original)
            if masses.get(original_word, 0) > 0 and sum(math.exp(s["logp"]) for s in kept) < 1e-4:
                break
            cache.batch_select_indices(torch.tensor([s["parent"] for s in kept], device=self.device))
            logp, cache = self.next_logits(encoder,
                torch.tensor([[s["ids"][-1]] for s in kept], device=self.device), cache)
            active = kept
        if masses.get(original_word, 0) <= 0:
            raise ValueError(f"Original word was not completed: {original_word!r}")
        total = sum(masses.values())
        if not math.isfinite(total) or not 0 < total <= 1 + 2e-5:
            raise ValueError(f"Invalid completion probability mass: {total}")
        alternatives = sorted((w for w in masses if w != original_word and masses[w] > 0),
                              key=lambda w: (-masses[w], w))
        return [{"text": w, "completion_mass": min(1., masses[w])}
                for w in [original_word] + alternatives[:top_n - 1]]
