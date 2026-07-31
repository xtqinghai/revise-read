from __future__ import annotations

import hashlib
import math
import re


VECTOR_SIZE = 384


def text_vector(value: str) -> list[float]:
    normalized = re.sub(r"\s+", " ", value.casefold()).strip()
    vector = [0.0] * VECTOR_SIZE
    if not normalized:
        return vector
    compact = normalized.replace(" ", "")
    features: list[str] = []
    features.extend(re.findall(r"[a-z0-9]+", normalized))
    for size in (1, 2, 3):
        features.extend(
            compact[index : index + size]
            for index in range(max(0, len(compact) - size + 1))
        )
    for feature in features:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        index = int.from_bytes(digest, "little") % VECTOR_SIZE
        sign = 1.0 if digest[0] & 1 else -1.0
        vector[index] += sign
    length = math.sqrt(sum(item * item for item in vector))
    return [item / length for item in vector] if length else vector


def cosine_similarity(first: list[float], second: list[float]) -> float:
    return sum(left * right for left, right in zip(first, second, strict=False))
