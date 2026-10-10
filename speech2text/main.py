"""WAV -> one JSON document on stdout; progress and errors go to stderr."""
import argparse
from bisect import bisect_right
from contextlib import redirect_stdout
from itertools import accumulate
import json
import math
from pathlib import Path
import re
import sys

import numpy as np
from scipy.signal import resample_poly
import soundfile as sf
import torch
from transformers import WhisperForConditionalGeneration, WhisperProcessor
from transformers.modeling_outputs import BaseModelOutput

RATE = 16000
MAX_SECONDS = 15
DEFAULT_MODEL = "openai/whisper-large-v3-turbo"


def read_wav(path):
    if not path.is_file() or path.suffix.lower() != ".wav":
        raise ValueError(f"Expected an existing WAV file: {path}")
    audio, rate = sf.read(path, dtype="float32", always_2d=True)
    if not len(audio) or not np.isfinite(audio).all():
        raise ValueError("WAV must contain nonempty, finite audio samples")
    audio = audio.mean(axis=1, dtype=np.float32)
    if rate != RATE:
        divisor = math.gcd(rate, RATE)
        audio = resample_poly(audio, RATE // divisor, rate // divisor).astype(np.float32)
    if not np.isfinite(audio).all():
        raise ValueError("Resampling produced nonfinite audio")
    return np.ascontiguousarray(audio)


def split_ranges(sample_count, speech_ends, rate=RATE):
    """VAD ends are boundary hints; keep every sample exactly once."""
    boundaries = sorted({min(sample_count, int(end) + round(.2 * rate)) for end in speech_ends})
    result, start = [], 0
    while start < sample_count:
        end = min(start + MAX_SECONDS * rate, sample_count)
        if end < sample_count:
            index = bisect_right(boundaries, end) - 1
            if index >= 0 and boundaries[index] > start:
                end = boundaries[index]
        result.append((start, end))
        start = end
    return result


def vad_ranges(audio):
    from silero_vad import get_speech_timestamps, load_silero_vad
    with torch.inference_mode():
        speech = get_speech_timestamps(torch.from_numpy(audio), load_silero_vad().cpu().eval(),
            sampling_rate=RATE, threshold=.5, min_speech_duration_ms=100,
            min_silence_duration_ms=200, speech_pad_ms=0)
    return split_ranges(len(audio), [s["end"] for s in speech])


def token_bytes(tokenizer):
    # Whisper uses GPT-2's reversible byte alphabet, including partial UTF-8 tokens.
    values = list(range(33, 127)) + list(range(161, 173)) + list(range(174, 256))
    missing = [i for i in range(256) if i not in values]
    decoder = dict(zip(map(chr, values + list(range(256, 256 + len(missing)))), values + missing))
    return [bytes(decoder[c] for c in tokenizer.convert_ids_to_tokens(i))
            for i in range(tokenizer.eos_token_id)]


def selected_nll(logits, ids):
    ids = torch.as_tensor(ids, device=logits.device)
    values = -logits.float().log_softmax(-1).gather(1, ids[:, None]).squeeze(1)
    if not torch.isfinite(values).all():
        raise ValueError("Nonfinite selected-token NLL")
    return values.cpu().tolist()


def score_words(text, pieces, nlls):
    if len(pieces) != len(nlls) or b"".join(pieces).decode("utf-8") != text:
        raise ValueError("Token bytes do not reconstruct the transcription")
    if any(not math.isfinite(n) or n < 0 for n in nlls):
        raise ValueError("Token NLL must be finite and nonnegative")
    char_edges = list(accumulate([len(c.encode("utf-8")) for c in text], initial=0))
    edges = list(accumulate(map(len, pieces), initial=0))
    data = b"".join(pieces)
    words, spans, used = [], [], set()
    for match in re.finditer(r"\S+", text):
        a, b = char_edges[match.start()], char_edges[match.end()]
        indices = [i for i in range(len(pieces)) if edges[i + 1] > a and edges[i] < b]
        if not indices:
            raise ValueError("Transcribed word has no contributing tokens")
        words.append({"nll": sum(nlls[i] for i in indices) / len(indices),
            "token_count": len(indices), "top_n": [{"text": match.group(), "completion_mass": None}]})
        spans.append((indices[0], indices[-1], data[edges[indices[0]]:a]))
        used.update(indices)
    mean = sum(nlls[i] for i in sorted(used)) / len(used) if used else None
    return words, mean, spans


def generation_path(out, eos):
    sequence = out.sequences[0].tolist()
    ancestry = out.beam_indices[0].tolist()
    count = sum(i >= 0 for i in ancestry)
    prefix_size = len(sequence) - count
    if count == 0 or prefix_size <= 0 or count > len(out.logits) or any(i < 0 for i in ancestry[:count]):
        raise ValueError("Generation tokens and beam logits do not align")
    generated = sequence[prefix_size:]
    if eos not in generated:
        raise ValueError("Generation ended without EOS; refusing a truncated transcription")
    size = generated.index(eos) + 1
    logits = torch.stack([out.logits[i][ancestry[i]] for i in range(size)])
    return sequence[:prefix_size], generated[:size], logits


@torch.inference_mode()
def decode_segment(audio, processor, model, language, device, pieces, completer=None, top_n=1):
    features = processor.feature_extractor(audio, sampling_rate=RATE,
        return_attention_mask=True, return_tensors="pt")
    encoder = model.model.encoder(features.input_features.to(device), return_dict=True)
    captured = []
    original = model._postprocess_outputs

    def capture(*args, **kwargs):
        captured.append(kwargs["seek_outputs"])
        return original(*args, **kwargs)

    # Transformers 5.17.0 slices away beam rows in Whisper postprocessing.
    # Preserve GenerationMixin's raw output so final beam ancestry remains usable.
    model._postprocess_outputs = capture
    try:
        model.generate(encoder_outputs=BaseModelOutput(last_hidden_state=encoder.last_hidden_state),
            attention_mask=features.attention_mask.to(device), language=language,
            task="transcribe", return_timestamps=False, num_beams=3, do_sample=False,
            temperature=0., max_new_tokens=444, return_dict_in_generate=True,
            output_logits=True, output_scores=True, force_unique_generate_call=True,
            length_penalty=1., early_stopping=False)
    finally:
        del model._postprocess_outputs
    if len(captured) != 1:
        raise ValueError("Expected one generation call per independent segment")
    prefix, generated, logits = generation_path(captured[0], processor.tokenizer.eos_token_id)
    detected = next((name[2:-2] for name, tid in model.generation_config.lang_to_id.items() if tid in prefix), None)
    if detected not in ("ko", "en"):
        raise ValueError(f"Detected unsupported language {detected!r}; specify --language ko or en")
    nlls = selected_nll(logits, generated)
    ids = [tid for tid in generated if tid < len(pieces)]
    scores = [n for tid, n in zip(generated, nlls) if tid < len(pieces)]
    text = processor.tokenizer.decode(prefix + generated, skip_special_tokens=True,
                                      clean_up_tokenization_spaces=False)
    words, mean, spans = score_words(text, [pieces[i] for i in ids], scores)
    # Free the vocabulary-sized generation trace before optional candidate search.
    del logits, captured
    if completer is not None:
        used, count = set(), 0
        for wid in sorted(range(len(words)), key=lambda i: (-words[i]["nll"], i)):
            first, last, fixed_left = spans[wid]
            steps = set(range(first, last + 1))
            if len(steps) > completer.max_tokens or steps & used:
                continue
            words[wid]["top_n"] = completer.complete(encoder.last_hidden_state,
                prefix + ids[:first], fixed_left, ids[first:last + 1], words[wid]["top_n"][0]["text"], top_n)
            used.update(steps)
            count += 1
            if count == 2:
                break
    return text.strip(), words, mean, detected


def document(metadata, segments):
    eligible = [s for s in segments if s["text"] and s["nll"] is not None]
    chosen = {s["id"] for s in sorted(eligible, key=lambda s: (-s["nll"], s["id"]))[:(len(eligible) + 1) // 2]}
    for segment in segments:
        segment["low_confidence"] = segment["id"] in chosen
    return {"metadata": metadata, "text": " ".join(s["text"] for s in segments if s["text"]), "segments": segments}


def transcribe(args):
    torch.set_num_threads(4)
    audio = read_wav(args.wav)
    ranges = vad_ranges(audio)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    language = None if args.language == "auto" else args.language
    model = processor = pieces = completer = None
    segments = []
    for index, (start, end) in enumerate(ranges):
        chunk = audio[start:end]
        text, words, mean = "", [], None
        # Exact digital silence can be returned without loading Whisper.
        if np.any(chunk):
            if model is None:
                processor = WhisperProcessor.from_pretrained(args.model)
                model = WhisperForConditionalGeneration.from_pretrained(args.model,
                    dtype=torch.float32, attn_implementation="eager").to(device).eval()
                pieces = token_bytes(processor.tokenizer)
                if args.word_top_n > 1:
                    from word_candidates import WordCompleter
                    completer = WordCompleter(model, device, pieces, processor.tokenizer.eos_token_id)
            text, words, mean, language = decode_segment(chunk, processor, model, language,
                device, pieces, completer, args.word_top_n)
        segments.append({"id": index, "start": start / RATE, "end": end / RATE,
                         "text": text, "nll": mean, "words": words})
        print(f"Segment {index + 1}/{len(ranges)}: {start / RATE:.2f}-{end / RATE:.2f}s", file=sys.stderr)
    return document({"model": args.model, "language": language, "sample_rate": RATE,
        "duration_seconds": len(audio) / RATE, "max_segment_seconds": MAX_SECONDS,
        "word_top_n": args.word_top_n}, segments)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    parser.add_argument("--language", choices=("ko", "en", "auto"), default="auto")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--word-top-n", type=int, choices=range(1, 11), default=1)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    with redirect_stdout(sys.stderr):
        result = transcribe(args)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
