"""Version-pinned Whisper beam/DTW adapter with compact generation traces."""

import gc
from importlib.metadata import version
from itertools import accumulate
import math
import re

from .audio import read_chunk, standard_sample_count
from .contracts import InvalidUtf8Chunk, SttResult, Token, TruncatedChunk, Word, mean_nll, require, validate_spans, validate_stt_result
from .errors import BatchOOM, PipelineError
from .runtime import Cancellation, RATE


def token_bytes(tokenizer):
    # GPT-2's byte alphabet represents even partial UTF-8 bytes reversibly.
    values = list(range(33, 127)) + list(range(161, 173)) + list(range(174, 256))
    missing = [i for i in range(256) if i not in values]
    decoder = dict(zip(map(chr, values + list(range(256, 256 + len(missing)))), values + missing))
    return [bytes(decoder[c] for c in tokenizer.convert_ids_to_tokens(i)) for i in range(tokenizer.eos_token_id)]


def selected_nll(logits, ids):
    import torch
    ids = torch.as_tensor(ids, device=logits.device)
    values = -logits.float().log_softmax(-1).gather(1, ids[:, None]).squeeze(1)
    require(bool(torch.isfinite(values).all()) and bool((values >= 0).all()), "Invalid selected-token NLL.")
    return values.cpu().tolist()


def replay_nll(projection, hidden_steps, path, ids, *, rows_per_block=32):
    """Re-project only the winning path, with bounded full-vocabulary scratch.

    Store the actual autoregressive hidden states rather than re-running the
    decoder: this preserves its audio/prefix/cache conditioning. BF16/FP16 GEMM
    tiling can change rounding slightly when projection batch shapes differ.
    """
    import torch
    require(type(rows_per_block) is int and rows_per_block > 0, "Invalid NLL block size.")
    require(len(path) == len(ids) <= len(hidden_steps), "NLL replay path does not align.")
    values = []
    for start in range(0, len(ids), rows_per_block):
        end = min(start + rows_per_block, len(ids))
        hidden = torch.stack([hidden_steps[i][path[i]] for i in range(start, end)])
        values.extend(selected_nll(projection(hidden), ids[start:end]))
    return values


def compact_timestamps(model, extract, sequences, ancestry, attention_steps, alignment_heads, num_frames):
    """Gather selected heads/ancestry before HF's concatenate-all-layers DTW.

    The first cached step includes the prompt. Negative ancestry is gathered
    from beam zero just as in Transformers 5.17, including padded time columns.
    """
    import torch
    from transformers.generation.utils import GenerateEncoderDecoderOutput

    layer_heads = {layer: [head for l, head in alignment_heads if l == layer] for layer, _ in alignment_heads}
    require(bool(alignment_heads) and len(attention_steps) == len(layer_heads), "Missing alignment heads.")
    slots = [(layer, layer_heads[layer].index(head)) for layer, head in alignment_heads]
    steps = int((ancestry >= 0).sum(-1).max())
    require(steps > 0 and all(len(values) >= steps for values in attention_steps.values()), "Missing attention steps.")
    selected = []
    for step in range(steps):
        parents = ancestry[:, step].long().clamp_min(0)
        selected.append(torch.stack([attention_steps[layer][step][:, slot].index_select(0, parents)
                                     for layer, slot in slots], dim=1))
    weights = torch.cat(selected, dim=2)
    del selected
    # The pinned helper indexes every decoder layer before selecting heads.
    # Alias this compact tensor across layers, with all selected heads in layer
    # zero; its temporary concatenations now contain no unused beams/heads.
    aligned = GenerateEncoderDecoderOutput(sequences=sequences,
        cross_attentions=(tuple(weights for _ in range(model.config.decoder_layers)),))
    prefix = sequences.shape[1] - ancestry.shape[1]
    return extract(aligned, [(0, i) for i in range(len(slots))],
                   num_frames=num_frames, num_input_ids=prefix)


def winning_path(sequence, parents, logit_steps, row_id, beams, eos):
    """Transformers 5.17 beam_indices omit prompt columns and pad with -1."""
    prefix = len(sequence) - len(parents)
    steps = sum(parent >= 0 for parent in parents)
    require(prefix > 0 and 0 < steps <= logit_steps, "Generation prompt and beam path do not align.")
    require(all(row_id * beams <= p < (row_id + 1) * beams for p in parents[:steps]) and
            all(p < 0 for p in parents[steps:]), "Beam ancestry crosses samples or is discontinuous.")
    generated = sequence[prefix:prefix + steps]
    if eos not in generated:
        raise PipelineError("STT_TRUNCATED", "Whisper did not generate EOS; refusing a truncated transcription.")
    generated = generated[:generated.index(eos) + 1]
    return prefix, generated, parents[:len(generated)]


def word_references(text, pieces):
    require(b"".join(pieces).decode("utf-8") == text, "Text tokens do not reconstruct the decoded transcription.")
    char_edges = list(accumulate((len(char.encode("utf-8")) for char in text), initial=0))
    edges = list(accumulate(map(len, pieces), initial=0))
    result = []
    for match in re.finditer(r"\S+", text):
        a, b = char_edges[match.start()], char_edges[match.end()]
        refs = tuple(i for i in range(len(pieces)) if edges[i + 1] > a and edges[i] < b)
        require(bool(refs), "A text unit has no contributing tokens.")
        result.append((match.group(), refs))
    return result


def classify_word_references(segment_id, text, pieces):
    """Only malformed generated bytes permit bounded retry/drop.

    Decode the entire stream together: valid split characters and literal
    U+FFFD remain ordinary text. A valid-byte/text mismatch is still an error.
    """
    try:
        return word_references(text, pieces)
    except UnicodeDecodeError as error:
        return InvalidUtf8Chunk(segment_id, error.start, error.end, len(error.object))


def local_interval(times, first, end, length):
    if times is None or end >= len(times):
        return None, None
    a, b = times[first], times[end]
    if not math.isfinite(a) or not math.isfinite(b) or not 0 <= a < b <= length / RATE:
        return None, None
    a, b = round(a * RATE), round(b * RATE)
    return (a, b) if 0 <= a < b <= length else (None, None)


class WhisperStt:
    def __init__(self, settings, *, cancellation=None, log=lambda _: None):
        self.settings = settings
        self.cancellation = cancellation or Cancellation()
        self.log = log
        self.model = self.processor = self.pieces = None

    def _load(self):
        if self.model is not None:
            return
        self.cancellation.check()
        if version("transformers") != "5.17.0":
            raise PipelineError("RUNTIME_MISMATCH", "The prototype beam/DTW adapter requires transformers==5.17.0.")
        if not self.settings.whisper_model.is_dir():
            raise PipelineError("MODEL_MISSING", f"Missing local Whisper model: {self.settings.whisper_model}")
        import torch
        from transformers import WhisperForConditionalGeneration, WhisperProcessor

        torch.set_num_threads(4)
        torch.manual_seed(42)
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = (torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16) if self.device == "cuda" else torch.float32
        require(type(self.settings.beams) is int and self.settings.beams >= 2, "The prototype requires beam search.")
        require(0 < self.settings.max_new_tokens <= 444, "Invalid Whisper token limit.")
        processor = WhisperProcessor.from_pretrained(self.settings.whisper_model, local_files_only=True)
        model = WhisperForConditionalGeneration.from_pretrained(self.settings.whisper_model, local_files_only=True,
                     dtype=dtype, attn_implementation="sdpa").to(self.device).eval()
        pieces = token_bytes(processor.tokenizer)
        # Publish a fully initialized adapter only. A failed load may be retried
        # by a later file without leaving a half-initialized persistent model.
        self.processor, self.model, self.pieces = processor, model, pieces
        self.log(f"STT: local whisper-large-v3-turbo, {self.device}, {dtype}, beams={self.settings.beams}.")

    def decode_batch(self, wav_path, chunks):
        if not chunks:
            return []
        import torch
        try:
            return self._decode_batch(wav_path, chunks)
        except torch.cuda.OutOfMemoryError:
            raise BatchOOM() from None

    def _decode_batch(self, wav_path, chunks):
        import soundfile as sf
        import torch
        from transformers.modeling_outputs import BaseModelOutput
        from transformers.generation.utils import GenerateBeamEncoderDecoderOutput

        self._load()
        self.cancellation.check()
        count = standard_sample_count(wav_path)
        validate_spans([s for c in chunks for s in c.spans], count)
        require(all(c.spans and 0 < c.length <= self.settings.max_samples for c in chunks), "Invalid STT chunk length.")
        with sf.SoundFile(wav_path) as stream:
            clips = [read_chunk(stream, chunk) for chunk in chunks]
        with torch.inference_mode():
            self.model.set_attn_implementation("sdpa")
            features = self.processor.feature_extractor(clips, sampling_rate=RATE,
                       return_attention_mask=True, return_tensors="pt")
            encoded = self.model.model.encoder(features.input_features.to(device=self.device, dtype=self.model.dtype), return_dict=True)
            # Preserve the baseline decoder arithmetic while avoiding attention
            # histories. SDPA remains in use for the audio encoder above.
            self.model.model.config._attn_implementation = "eager"
            captured = []
            hidden_steps = []
            alignment_heads = self.model.generation_config.alignment_heads
            layer_heads = {layer: [head for l, head in alignment_heads if l == layer] for layer, _ in alignment_heads}
            attention_steps = {layer: [] for layer in layer_heads}
            original_postprocess = self.model._postprocess_outputs
            original_timestamps = self.model._extract_token_timestamps

            def retain_hidden(module, args):
                # A clone prevents the prefill view from retaining every prompt
                # position. No vocabulary-sized tensor survives this forward.
                hidden_steps.append(args[0][:, -1, :].detach().clone())

            def retain_attention(layer, heads):
                indices = torch.tensor(heads, device=self.device)

                def retain(module, args, output):
                    require(output[1] is not None, "Alignment capture requires eager attention.")
                    attention_steps[layer].append(output[1].index_select(1, indices).detach())
                return retain

            def capture(*args, **kwargs):
                output = kwargs["seek_outputs"]
                require(output.logits is None and output.scores is None and output.cross_attentions is None,
                        "Whisper unexpectedly retained generation histories.")
                # HF's postprocessor otherwise copies the unused KV cache to
                # CPU for every sample. Keep only the sequence and ancestry.
                minimal = GenerateBeamEncoderDecoderOutput(sequences=output.sequences, beam_indices=output.beam_indices)
                captured.append(minimal)
                kwargs["seek_outputs"] = minimal
                return original_postprocess(*args, **kwargs)

            def extract(outputs, *args, **kwargs):
                try:
                    return original_timestamps(outputs, *args, **kwargs)
                except (ValueError, IndexError, FloatingPointError) as error:
                    # Time extraction alone failed; generation/NLL remain valid.
                    self.log(f"TIMESTAMP_WARNING: {type(error).__name__}; retaining text for fallback.")
                    return torch.full(outputs.sequences.shape, float("nan"), device=outputs.sequences.device)

            self.model._postprocess_outputs = capture
            hooks = []
            try:
                hooks.append(self.model.proj_out.register_forward_pre_hook(retain_hidden))
                for layer, heads in layer_heads.items():
                    hooks.append(self.model.model.decoder.layers[layer].encoder_attn.register_forward_hook(retain_attention(layer, heads)))
                self.model.generate(encoder_outputs=BaseModelOutput(last_hidden_state=encoded.last_hidden_state),
                    attention_mask=features.attention_mask.to(self.device), language="ko", task="transcribe",
                    return_timestamps=False, return_token_timestamps=False, num_beams=self.settings.beams,
                    do_sample=False, temperature=0.0, max_new_tokens=self.settings.max_new_tokens,
                    return_dict_in_generate=True, output_logits=False, output_scores=False, output_attentions=False,
                    force_unique_generate_call=True, length_penalty=1.0, early_stopping=False)
            finally:
                for hook in hooks:
                    hook.remove()
                del self.model._postprocess_outputs
            self.cancellation.check()
            require(self.model.model.config._attn_implementation == "eager", "DTW requires eager decoder attention.")
            require(len(captured) == 1, "Expected one short-form Whisper generation call.")
            raw = captured[0]
            sequences, ancestry = raw.sequences.tolist(), raw.beam_indices.tolist()
            require(len(sequences) == len(ancestry) == len(chunks), "Whisper output batch size mismatch.")
            eos, results = self.processor.tokenizer.eos_token_id, []
            paths = []
            for row, (sequence, parents) in enumerate(zip(sequences, ancestry)):
                try:
                    paths.append(winning_path(sequence, parents, len(hidden_steps), row, self.settings.beams, eos))
                except PipelineError as error:
                    if error.code != "STT_TRUNCATED":
                        raise
                    # Only this exact exhaustion condition permits subdivision
                    # and eventual omission. An unexplained early stop is an
                    # error, not a reason to discard possible speech.
                    require(sum(p >= 0 for p in parents) == len(hidden_steps) == self.settings.max_new_tokens,
                            "Whisper stopped without EOS before exhausting the token limit.")
                    paths.append(None)
            valid_rows = [row for row, path in enumerate(paths) if path is not None]
            timestamps = {}
            if valid_rows:
                indices = torch.tensor(valid_rows, device=self.device)
                times = compact_timestamps(self.model, extract, raw.sequences.index_select(0, indices),
                    raw.beam_indices.index_select(0, indices), attention_steps, alignment_heads,
                    features.attention_mask[valid_rows].sum(-1).cpu()).tolist()
                timestamps = dict(zip(valid_rows, times))
            del attention_steps
            for row, (sequence, path_info, chunk) in enumerate(zip(sequences, paths, chunks)):
                self.cancellation.check()
                if path_info is None:
                    results.append(TruncatedChunk(chunk.segment_id, self.settings.max_new_tokens))
                    continue
                prefix, generated, path = path_info
                times = timestamps[row]
                nlls = replay_nll(self.model.proj_out, hidden_steps, path, generated)
                positions = [i for i, token_id in enumerate(generated) if token_id < len(self.pieces)]
                ids = [generated[i] for i in positions]
                text = self.processor.tokenizer.decode(sequence[:prefix] + generated, skip_special_tokens=True,
                            clean_up_tokenization_spaces=False)
                pieces = [self.pieces[token_id] for token_id in ids]
                references = classify_word_references(chunk.segment_id, text, pieces)
                if isinstance(references, InvalidUtf8Chunk):
                    results.append(references)
                    continue
                if not references:
                    results.append(SttResult(chunk.segment_id, (), ()))
                    continue
                tokens = tuple(Token(token_id, nlls[pos]) for token_id, pos in zip(ids, positions))
                words = []
                for text, refs in references:
                    start, end = local_interval(times, prefix + positions[refs[0]], prefix + positions[refs[-1]] + 1, chunk.length)
                    words.append(Word(start, end, text, refs, mean_nll(tokens, refs)))
                result = SttResult(chunk.segment_id, tokens, tuple(words))
                validate_stt_result(result, chunk)
                results.append(result)
            return results

    def release_failed_batch(self):
        import torch
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    def close(self):
        self.model = self.processor = self.pieces = None
        self.release_failed_batch()
