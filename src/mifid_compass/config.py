"""Application settings, loaded from environment variables and `.env`."""

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="MIFID_", extra="ignore")

    # Paths
    data_dir: Path = Path("data")
    manifest_path: Path = Path("data/manifest.yaml")
    eval_config_path: Path = Path("configs/eval.yaml")

    # LLM provider: one variable switches local vs hosted.
    llm_provider: Literal["ollama", "anthropic", "openai_compatible"] = "ollama"
    llm_model: str = "qwen2.5:7b-instruct"
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_timeout_s: float = 120.0
    # Output budget. Thinking models (e.g. gemini-3.5-flash-lite) spend reasoning tokens from it,
    # so a low value can leave no room for the answer.
    llm_max_tokens: int = 1024
    # Hosted providers: retries on HTTP 429/5xx with exponential backoff (base * 2**attempt;
    # the anthropic SDK has its own backoff and ignores the base).
    llm_max_retries: int = 3
    llm_backoff_base_s: float = 2.0
    # A 429 asking to wait longer than this (a per-day quota) fails at once instead of
    # sleeping for hours; the generation benchmark then stops and can be resumed.
    llm_max_retry_after_s: float = 120.0

    # LLM-as-judge for the generation benchmark (eval.generation, ADR 0011). A different
    # provider from the generator, so the model does not grade its own answers. Unset
    # judge_provider = no judge (only the deterministic metrics are computed).
    judge_provider: Literal["ollama", "anthropic", "openai_compatible"] | None = None
    judge_model: str = "openai/gpt-oss-120b"
    judge_base_url: str | None = None
    judge_api_key: str | None = None
    judge_timeout_s: float = 120.0
    judge_max_tokens: int = 4096
    judge_max_retries: int = 3
    judge_backoff_base_s: float = 5.0
    judge_max_retry_after_s: float = 120.0

    # Retrieval
    embedding_model: str = "BAAI/bge-m3"
    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    # Qdrant: a server if `qdrant_url` is set (docker compose), else embedded local mode.
    qdrant_url: str | None = None
    qdrant_path: Path = Path("data/index/qdrant")
    qdrant_collection: str = "mifid_compass"
    docstore_path: Path = Path("data/index/docstore.sqlite")

    # Serving (Phase 7): the API loads these configs once at start-up.
    retrieval_config_path: Path = Path("configs/retrieval.yaml")
    generation_config_path: Path = Path("configs/generation.yaml")
    observability_config_path: Path = Path("configs/observability.yaml")

    # Langfuse tracing over OpenTelemetry (ADR 0013). Unset secret key = local JSONL only.
    # Cloud: host https://cloud.langfuse.com (EU) and project id (Bearer auth). Self-hosted
    # instances without project-id auth: leave project id unset and set the public key
    # (Basic auth public:secret).
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_secret_key: str | None = None
    langfuse_public_key: str | None = None
    langfuse_project_id: str | None = None

    # Downloads
    http_timeout_s: float = 60.0
    user_agent: str = "mifid-compass/0.1 (research project)"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    def judge_settings(self) -> "Settings | None":
        """These settings with the judge in the llm_* fields (for `get_llm`); None if unset."""
        if self.judge_provider is None:
            return None
        return self.model_copy(update={
            "llm_provider": self.judge_provider, "llm_model": self.judge_model,
            "llm_base_url": self.judge_base_url, "llm_api_key": self.judge_api_key,
            "llm_timeout_s": self.judge_timeout_s, "llm_max_tokens": self.judge_max_tokens,
            "llm_max_retries": self.judge_max_retries,
            "llm_backoff_base_s": self.judge_backoff_base_s,
            "llm_max_retry_after_s": self.judge_max_retry_after_s,
        })  # fmt: skip

    def docstore_for(self, collection: str) -> Path:
        """Docstore of a Qdrant collection.

        The default collection uses `docstore_path`; any other one (e.g. the ablation
        collections) gets `docstore.<collection>.sqlite` next to it, so they never clash.
        """
        if collection == self.qdrant_collection:
            return self.docstore_path
        return self.docstore_path.with_name(f"docstore.{collection}.sqlite")


def get_settings() -> Settings:
    return Settings()
