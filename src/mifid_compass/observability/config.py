"""Observability settings, loaded from configs/observability.yaml (defaults when missing).

Prices are per million tokens. Free tiers are priced at 0 so a trace still says "this
query cost nothing" instead of "unknown"; a model with no price gets no cost (None).
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from mifid_compass.llm import Usage


class Price(BaseModel):
    input_per_mtok: float = Field(ge=0)
    output_per_mtok: float = Field(ge=0)


class ObservabilityConfig(BaseModel):
    enabled: bool = True
    # one JSON line per trace (request); summarised by `observability.report`
    jsonl_path: Path | None = Path("data/traces/traces.jsonl")
    # record the question, prompts and answers in the spans (public regulatory content);
    # set to false if questions may hold client data
    capture_content: bool = True
    max_content_chars: int = Field(default=4000, gt=0)
    currency: str = "USD"
    # model id (the part after "provider:" in the LLM name, e.g. gemini-2.5-flash) -> price
    prices: dict[str, Price] = Field(default_factory=dict)

    def price_for(self, llm_name: str) -> Price | None:
        """Price of `llm_name` ("openai_compatible:gemini-2.5-flash" or "gemini-2.5-flash")."""
        if llm_name in self.prices:
            return self.prices[llm_name]
        return self.prices.get(llm_name.split(":", 1)[-1])

    def cost(self, llm_name: str, usage: Usage | None) -> float | None:
        price = self.price_for(llm_name)
        if price is None or usage is None:
            return None
        return (usage.prompt_tokens * price.input_per_mtok
                + usage.completion_tokens * price.output_per_mtok) / 1_000_000  # fmt: skip

    def clip(self, text: str) -> str:
        if len(text) <= self.max_content_chars:
            return text
        return text[: self.max_content_chars] + f" [... {len(text)} chars]"


def load_observability_config(path: Path | None) -> ObservabilityConfig:
    if path is None or not path.exists():
        return ObservabilityConfig()
    with path.open(encoding="utf-8") as f:
        return ObservabilityConfig.model_validate(yaml.safe_load(f) or {})
