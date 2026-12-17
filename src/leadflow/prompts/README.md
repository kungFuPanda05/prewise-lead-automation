# Qualification prompt pack

| Version | Files | Purpose |
| --- | --- | --- |
| v1 | [Direct extraction](v1.md) | Short baseline with the same structured contract |
| v2 | [Evidence-led extraction](v2.md) | Explicit intent and risk labels, catalog cues, uncertainty handling and a code-switching example |
| Repair v1 | [Repair instruction](repair.md) | Regenerate a schema-invalid response from the same input |
| Schema v1 | [JSON Schema](schema.v1.json) | All keys required, nullable evidence, enum constraints and no arbitrary extra properties |

The Pydantic contract adds cross-field evidence checks and validates the constrained response locally. The user message contains one JSON string field named `message`. The agent emits fields and evidence. The workflow grounds spans against the input and decides actions in code. Audit records identify the prompt and model and preserve only response fingerprints, categorical labels and span presence.

The [webhook, event and CRM models](../schema.py) produce the API schemas. The checked-in extraction schema is the versioned snapshot of `Extraction.model_json_schema()`.
