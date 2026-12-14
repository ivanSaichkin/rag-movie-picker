from movie_rag.encoders.base import DenseVector, TextEncoder


class E5Encoder(TextEncoder[DenseVector]):
    DIMENSION = 384
    MODEL_ID = "intfloat/multilingual-e5-small"
    REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"

    def __init__(self, *, device: str, batch_size: int, local_only: bool) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")

        from sentence_transformers import SentenceTransformer

        self._model = SentenceTransformer(self.MODEL_ID, revision=self.REVISION, device=device, local_files_only=local_only)
        self._batch_size = batch_size

    def encode_query(self, text: str) -> DenseVector:
        embedding = self._model.encode(f"query: {text}", normalize_embeddings=True, convert_to_numpy=True)
        return embedding.tolist()

    def encode_documents(self, texts: list[str]) -> list[DenseVector]:
        if not texts:
            return []

        passages = [f"passage: {text}" for text in texts]
        embeddings = self._model.encode(passages, batch_size=self._batch_size, normalize_embeddings=True, convert_to_numpy=True)
        return embeddings.tolist()
