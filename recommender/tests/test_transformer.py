import os

import pytest

from movie_rag.encoders.e5 import E5Encoder


@pytest.mark.model
@pytest.mark.skipif(os.environ.get("RUN_MODEL_TESTS") != "1", reason="Opt-in locally cached transformer test")
def test_real_cached_transformer():
    import numpy as np

    encoder = E5Encoder(local_only=True, device="cpu", batch_size=2)
    documents = encoder.encode_documents(
        [
            "Astronauts explore distant planets aboard a spaceship.",
            "A family runs a restaurant and cooks traditional food.",
        ]
    )
    query = encoder.encode_query("Космическое путешествие к другим планетам")
    assert len(query) == encoder.DIMENSION
    assert np.linalg.norm(query) == pytest.approx(1, abs=1e-5)
    assert np.dot(query, documents[0]) > np.dot(query, documents[1])
