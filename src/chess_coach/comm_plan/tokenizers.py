"""Digest-verified local tokenizers. Asset loading never contacts a server."""

import os
import tempfile
from base64 import b64decode
from collections.abc import Callable
from functools import lru_cache
from hashlib import sha1, sha256
from pathlib import Path

OPENAI_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
OPENAI_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
GEMINI_SHA256 = "1299c11d7cf632ef3b4e11937501358ada021bbdf7c47638d13c0ee982f2e79c"


class TokenizerUnavailable(ValueError):
    """The selected model lacks a usable verified local tokenizer."""


def verified_bytes(path: Path, digest: str) -> bytes:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise TokenizerUnavailable("TOKENIZER_ASSET_UNAVAILABLE") from exc
    if sha256(data).hexdigest() != digest:
        raise TokenizerUnavailable("TOKENIZER_DIGEST_MISMATCH")
    return data


@lru_cache(maxsize=4)
def _openai_encoder(data: bytes) -> Callable[[str], int]:
    import tiktoken
    import tiktoken_ext.openai_public as official

    # Use the installed SDK's public encoding definition with the local ranks.
    # The official loader normally fetches a URL, so construct an isolated
    # function with a local loader in its globals instead.
    from types import FunctionType

    ranks = {b64decode(token): int(rank) for token, rank in map(bytes.split, data.splitlines())}

    def load_ranks(url: str, expected_hash: str):
        if url != OPENAI_URL or expected_hash != OPENAI_SHA256:
            raise TokenizerUnavailable("TOKENIZER_BINDING_MISMATCH")
        return ranks

    constructor = FunctionType(
        official.o200k_base.__code__,
        {**vars(official), "load_tiktoken_bpe": load_ranks},
    )
    encoder = tiktoken.Encoding(**constructor())
    return lambda text: len(encoder.encode_ordinary(text))


@lru_cache(maxsize=4)
def _gemini_encoder(data: bytes) -> Callable[[str], int]:
    import sentencepiece

    encoder = sentencepiece.SentencePieceProcessor(model_proto=data)
    return lambda text: len(encoder.encode(text))


def offline_token_counter(provider: str, model: str) -> Callable[[str], int]:
    """Resolve an SDK-supported model and verify the bytes read from disk."""
    if provider == "openai":
        from tiktoken.model import encoding_name_for_model

        try:
            encoding = encoding_name_for_model(model)
        except KeyError as exc:
            raise TokenizerUnavailable("TOKENIZER_MODEL_UNMAPPED") from exc
        if encoding != "o200k_base":
            raise TokenizerUnavailable("TOKENIZER_MODEL_UNMAPPED")
        root = Path(os.environ.get("TIKTOKEN_CACHE_DIR") or Path(tempfile.gettempdir()) / "data-gym-cache")
        path = Path(os.environ.get("ENGINE_OPENAI_TOKENIZER") or root / sha1(OPENAI_URL.encode()).hexdigest())
        return _openai_encoder(verified_bytes(path, OPENAI_SHA256))
    if provider == "gemini":
        from google.genai import _local_tokenizer_loader as sdk

        if sdk._GEMINI_MODELS_TO_TOKENIZER_NAMES.get(model) != "gemma3":
            raise TokenizerUnavailable("TOKENIZER_MODEL_UNMAPPED")
        tokenizer = sdk._TOKENIZERS["gemma3"]
        if tokenizer.model_hash != GEMINI_SHA256:
            raise TokenizerUnavailable("TOKENIZER_BINDING_MISMATCH")
        filename = sha1(tokenizer.model_url.encode()).hexdigest()
        path = Path(os.environ.get("ENGINE_GEMINI_TOKENIZER") or Path(tempfile.gettempdir()) / "vertexai_tokenizer_model" / filename)
        return _gemini_encoder(verified_bytes(path, GEMINI_SHA256))
    raise TokenizerUnavailable("PROVIDER_NOT_ALLOWED")
