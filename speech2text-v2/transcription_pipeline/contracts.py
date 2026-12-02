"""Small internal values and validation; no inference libraries are imported here."""

from dataclasses import dataclass
import math

from .errors import ContractError
from .runtime import RATE


def require(condition: bool, message: str):
    if not condition:
        raise ContractError(message)


def integer(value):
    return type(value) is int


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class Span:
    start_sample: int
    end_sample: int

    @property
    def length(self):
        return self.end_sample - self.start_sample


@dataclass(frozen=True)
class Chunk:
    segment_id: int
    spans: tuple[Span, ...]

    @property
    def length(self):
        return sum(span.length for span in self.spans)


@dataclass(frozen=True)
class Token:
    token_id: int
    nll: float


@dataclass(frozen=True)
class Word:
    start_sample: int | None
    end_sample: int | None
    text: str
    token_indices: tuple[int, ...]
    nll: float


@dataclass(frozen=True)
class SttResult:
    segment_id: int
    tokens: tuple[Token, ...]
    words: tuple[Word, ...]


@dataclass(frozen=True)
class TruncatedChunk:
    """Internal outcome only: selected sequence exhausted its limit without EOS."""

    segment_id: int
    generated_tokens: int
    code = "STT_TRUNCATED"


@dataclass(frozen=True)
class InvalidUtf8Chunk:
    """Internal outcome: the complete generated text byte stream is invalid."""

    segment_id: int
    byte_start: int
    byte_end: int
    byte_length: int
    code = "STT_INVALID_UTF8"


def validate_spans(spans, sample_count: int):
    require(integer(sample_count) and sample_count > 0, "Audio must have positive sample count.")
    previous = 0
    for span in spans:
        require(isinstance(span, Span), "Expected a Span.")
        require(integer(span.start_sample) and integer(span.end_sample), "Span coordinates must be integers.")
        require(0 <= span.start_sample < span.end_sample <= sample_count, "Span is outside the audio.")
        require(previous <= span.start_sample, "Spans must be chronological and nonoverlapping.")
        previous = span.end_sample


def validate_chunks(chunks, sample_count: int, max_samples: int = 30 * RATE):
    for expected, chunk in enumerate(chunks, 1):
        require(integer(chunk.segment_id) and chunk.segment_id == expected, "Chunk IDs must be consecutive from 1.")
        require(bool(chunk.spans), "A chunk must contain a span.")
        require(0 < chunk.length <= max_samples, "Chunk exceeds the maximum packed length.")
    validate_spans([span for chunk in chunks for span in chunk.spans], sample_count)


def mean_nll(tokens, indices):
    return math.fsum(tokens[i].nll for i in indices) / len(indices)


def validate_tokens(tokens):
    for token in tokens:
        require(integer(token.token_id) and token.token_id >= 0, "Invalid text token ID.")
        require(finite_number(token.nll) and token.nll >= 0, "Token NLL must be finite and nonnegative.")


def validate_reference(word, tokens):
    require(isinstance(word.text, str) and bool(word.text) and word.text == word.text.strip(), "Word text must be nonempty and trimmed.")
    refs = word.token_indices
    require(bool(refs) and all(integer(i) and 0 <= i < len(tokens) for i in refs), "Invalid token references.")
    require(list(refs) == sorted(set(refs)), "Token references must be sorted and unique.")
    require(finite_number(word.nll) and word.nll >= 0, "Word NLL must be finite and nonnegative.")
    require(math.isclose(word.nll, mean_nll(tokens, refs), rel_tol=1e-7, abs_tol=1e-8), "Word NLL does not match its token references.")


def validate_stt_result(result, chunk):
    require(integer(result.segment_id) and result.segment_id == chunk.segment_id, "STT result ID does not match its chunk.")
    validate_tokens(result.tokens)
    require(bool(result.tokens) or not result.words, "Words cannot exist without text tokens.")
    for word in result.words:
        validate_reference(word, result.tokens)
        a, b = word.start_sample, word.end_sample
        require((a is None) == (b is None), "Both timestamp endpoints must be null together.")
        if a is not None:
            require(integer(a) and integer(b) and 0 <= a < b <= chunk.length, "Invalid local word interval.")


def validate_document(document, sample_count: int):
    require(integer(sample_count) and sample_count > 0, "Final result requires nonempty decoded audio.")
    require(type(document) is dict and set(document) == {"vad_regions", "segments"}, "Invalid result object.")
    require(type(document["vad_regions"]) is list, "vad_regions must be an array.")
    previous_vad_end = 0.0
    for region in document["vad_regions"]:
        require(type(region) is dict and set(region) == {"start_sec", "end_sec"}, "Invalid VAD region fields.")
        a, b = region["start_sec"], region["end_sec"]
        require(finite_number(a) and finite_number(b) and 0 <= a < b <= sample_count / RATE, "Invalid VAD timestamp.")
        require(previous_vad_end <= a, "VAD regions overlap or are out of order.")
        previous_vad_end = b
    require(type(document["segments"]) is list, "segments must be an array.")
    previous_id, previous_end = 0, 0.0
    for segment in document["segments"]:
        require(type(segment) is dict and set(segment) == {"segment_id", "tokens", "words"}, "Invalid segment fields.")
        sid = segment["segment_id"]
        require(integer(sid) and sid > previous_id, "Output IDs must be positive and chronological.")
        previous_id = sid
        require(type(segment["tokens"]) is list and type(segment["words"]) is list, "tokens and words must be arrays.")
        tokens = []
        for token in segment["tokens"]:
            require(type(token) is dict and set(token) == {"token_id", "nll"}, "Invalid token fields.")
            tokens.append(Token(**token))
        validate_tokens(tokens)
        require(bool(segment["words"]), "Normal empty chunks are omitted from the final result.")
        for word in segment["words"]:
            require(type(word) is dict and set(word) == {"start_sec", "end_sec", "text", "token_indices", "nll"}, "Invalid word fields.")
            require(type(word["token_indices"]) is list, "token_indices must be an array.")
            validate_reference(Word(None, None, word["text"], tuple(word["token_indices"]), word["nll"]), tokens)
            a, b = word["start_sec"], word["end_sec"]
            require(finite_number(a) and finite_number(b) and 0 <= a < b <= sample_count / RATE, "Invalid final timestamp.")
            require(previous_end <= a, "Final word intervals overlap or are out of order.")
            previous_end = b
