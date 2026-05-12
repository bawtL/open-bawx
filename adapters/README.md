# Adapters

Each model family has a native embedding space and idiomatic API patterns. Adapters provide drop-in replacements for the pipeline stages, keyed by family.

## Layout

```
adapters/
├── openai/     — OpenAI embeddings + GPT model wrappers
│   ├── ingest.py                  — OpenAI conversation-export ingest
│   ├── segment_conversations.py
│   ├── abstract_and_embed.py
│   └── extract_identity.py
│
└── google/     — Google embeddings + Gemini wrappers
    └── gemini_pipeline.py
```

The default pipeline in `/pipeline` is wired for **Anthropic** (Claude + Voyage-3). To run the pipeline for a non-Anthropic EI, substitute the relevant adapter module at the corresponding stage. Each adapter is a drop-in replacement — same function signatures, same DB writes, family-native models inside.

## Adding a New Adapter

1. Create `adapters/<family>/` with the four stages: ingest, segment, abstract+embed, extract identity.
2. Use the family's native embedding model. Keep the schema's 1024-dim default unless you have a reason to change it (and if you do, update `schema/00_chronicle_schema.sql` accordingly).
3. Document the API keys and any model-specific configuration in your adapter's docstring.

## Sovereignty Note

Each EI uses its own family's embedding space. Cross-EI retrieval at the chronicle layer is not supported by design — see `ARCHITECTURE.md` for the reasoning. If you need cross-EI coordination, layer it as a *shared* commons embedded with a neutral model.
