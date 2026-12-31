"""An open model loaded in this process with `transformers` (the live demo, ADR 0019).

`LocalLLM` only adapts a function to the `LLM` protocol. The caller supplies the function
because on Hugging Face ZeroGPU it must be a module-level function with their decorator.

`load_generator` answers as `scripts/generate_offline.py` does (same chat template, greedy
decoding, no reasoning), so the figures measured on dev apply to the demo.
"""

import logging
from collections.abc import Callable
from typing import Any

from mifid_compass.llm import TRUNCATED, Completion, Usage

log = logging.getLogger(__name__)

Generate = Callable[[str, str], Completion]  # (system, prompt) -> completion


class LocalLLM:
    def __init__(self, model: str, generate: Generate) -> None:
        self.name = f"local:{model}"
        self._generate = generate

    def chat(self, prompt: str, system: str | None = None, json_mode: bool = False) -> Completion:
        """`json_mode` has no equivalent here: the prompt asks for JSON and the parser checks it."""
        return self._generate(system or "", prompt)

    def complete(self, prompt: str, system: str | None = None) -> str:
        completion = self.chat(prompt, system)
        if completion.truncated:
            log.warning("%s: answer truncated", self.name)
        return completion.text


def load_generator(
    model_id: str, revision: str, max_new_tokens: int, device: str = "cuda"
) -> Generate:
    """Load the model on `device` and return the function that answers one prompt."""
    import torch
    import transformers

    # untyped: transformers is an optional dependency, and these classes are recent
    auto: Any = transformers
    processor = auto.AutoProcessor.from_pretrained(model_id, revision=revision)
    model = auto.AutoModelForMultimodalLM.from_pretrained(model_id, revision=revision, dtype="auto")
    model = model.to(device).eval()
    eos = model.generation_config.eos_token_id
    stops = set(eos if isinstance(eos, list) else [eos])

    def generate(system: str, prompt: str) -> Completion:
        messages = [
            {"role": "system", "content": [{"type": "text", "text": system}]},
            {"role": "user", "content": [{"type": "text", "text": prompt}]},
        ]
        inputs = processor.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=True, return_dict=True,
            return_tensors="pt", enable_thinking=False,
        ).to(model.device)  # fmt: skip
        with torch.inference_mode():
            ids = model.generate(**inputs, max_new_tokens=max_new_tokens, do_sample=False)
        read = int(inputs["input_ids"].shape[1])
        new = ids[0, read:].tolist()
        return Completion(
            text=str(processor.decode(new, skip_special_tokens=True)).strip(),
            finish_reason="stop" if new and new[-1] in stops else TRUNCATED,
            usage=Usage(prompt_tokens=read, completion_tokens=len(new)),
        )

    return generate
