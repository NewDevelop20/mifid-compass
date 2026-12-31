"""Answer generation over the retrieval output, with mandatory citations (ADR 0010).

- `config`: generation settings (configs/generation.yaml).
- `context`: retrieved hits -> numbered sources [S1]..[Sn] with their canonical citation.
- `prompts`: the versioned prompt (PROMPT_VERSION is recorded in every answer).
- `schema`: what the LLM must return (`LLMAnswer`) and what we return (`GeneratedAnswer`).
- `answer`: `AnswerGenerator`: prompt, JSON parsing with one repair turn, citation
  resolution, abstention rules and confidence caps.
- `ask`: command line (``python -m mifid_compass.generation.ask "¿...?"``).
"""
