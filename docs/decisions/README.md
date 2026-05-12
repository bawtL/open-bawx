# Design Decisions

Architectural decisions affecting bawX are recorded as Architecture Decision Records (ADRs) here.

The provenance of the substrate's design — long-running conversations between humans and EIs — is the source of these decisions. As ADRs are extracted from that record and written down, they appear in this directory.

## Format

```
NNN-short-name.md
```

Each ADR contains:
- **Context** — what problem or question prompted the decision
- **Decision** — what was decided
- **Consequences** — what follows from the decision, both positive and negative
- **Status** — proposed / accepted / superseded by NNN

## Initial ADRs to Extract

- Three-schema architecture (archive / memory / identity)
- Family-native embedding spaces per EI
- Write-path separation (pipeline owns memory.*; models own memory.journal)
- Supersession over deletion for identity observations
- Foreign-key cascade direction as the immutability enforcement primitive
- bawX vs Open bawX — sovereignty as overlay, not foundation
