import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from movie_rag.encoders.e5 import E5Encoder


@pytest.fixture
def model_loader(monkeypatch):
    loader = Mock()
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=loader))
    return loader


def test_encode_query_returns_one_vector(model_loader):
    encoder = E5Encoder(device="cpu", batch_size=2, local_only=True)
    model = model_loader.return_value
    model.encode.return_value = np.array([0.0, 1.0])

    assert encoder.encode_query("кино про космос") == [0.0, 1.0]
    model_loader.assert_called_once_with(
        "intfloat/multilingual-e5-small", revision="614241f622f53c4eeff9890bdc4f31cfecc418b3", device="cpu", local_files_only=True
    )
    model.encode.assert_called_once_with("query: кино про космос", normalize_embeddings=True, convert_to_numpy=True)


def test_encode_documents_preserves_batch_order(model_loader):
    encoder = E5Encoder(device="cpu", batch_size=2, local_only=True)
    model = model_loader.return_value
    model.encode.return_value = np.array([[0.0, 1.0], [1.0, 0.0]])

    assert encoder.encode_documents(["Солярис", "Брат"]) == [[0.0, 1.0], [1.0, 0.0]]
    model.encode.assert_called_once_with(
        ["passage: Солярис", "passage: Брат"], batch_size=2, normalize_embeddings=True, convert_to_numpy=True
    )


def test_empty_document_batch(model_loader):
    encoder = E5Encoder(device="cpu", batch_size=2, local_only=True)
    assert encoder.encode_documents([]) == []
    model_loader.return_value.encode.assert_not_called()


def test_invalid_batch_size_fails_before_loading_model(model_loader):
    with pytest.raises(ValueError, match="batch_size"):
        E5Encoder(device="cpu", batch_size=0, local_only=True)
    model_loader.assert_not_called()
