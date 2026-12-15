# haparchida card contract (`haparchida.card/1`)

This kit is shared, byte for byte, by every haparchida repository that writes or reads cards:
- `haparchida-cde-json`
- `haparchida-ifc-json`
- `haparchida-vectorpdf-json`
- `haparchida-aec-orchestrator` (holds the canonical copy)

No repository imports code from another. They agree through files only: each converter writes a **card** next to its normal output, and the orchestrator reads all cards of a project and writes a **registry**. Converters may read that registry back with `--context`.

## Kit files

| File | Purpose |
|---|---|
| `CARD_SPEC.md` | This specification and the binding rules |
| `card_v1.schema.json` | JSON Schema (2020-12) of a card |
| `context_v1.schema.json` | The registry view that converters may read with `--context` |
| `vocab_v1.json` | English enums, alias tables (EN/DE/NL/FR/IT/ES/Nordic/PL), 7 role-code tables (a generic one, the UK National Annex to ISO 19650-2, and five based on other national guidance), area standards, vertical datums, contractual roles and the claim-key registry |
| `card_check.py` | Standard-library helpers: schema validation, `validate_card`, `validate_context`, IDs, hashing, `pseudonymize_actor`, and the shared parsers (levels, elevations, numbers, scales, dates, ISO 19650 names) |
| `KIT.sha256` | SHA-256 of every kit file; its own hash pins the kit version |

Never edit a copy in a converter. Change the canonical kit in the orchestrator, then run `haparchida-aec-orchestrator contract export --to <repo>/<package>/contract` and update that repo's `contract_pin.py`.

## The card

A card is one JSON file, `<slug>.card.json`, written with sorted keys, an indent of 2, UTF-8 and a trailing newline (`card_check.json_text`).

| Key | Meaning |
|---|---|
| `schema` | Always `haparchida.card/1` |
| `card_id` | `card_` + the first 16 hex characters of SHA-256 over `haparchida.card/1\|<tool>\|<source.sha256>` |
| `producer` | `tool`, `version`, `schema` (the native output schema), `generated_at` (RFC 3339 UTC with `Z`) |
| `source` | `kind` (`file` or `bundle`), `doc_id` (the first 12 characters of `sha256`), `sha256`, `filename` (base name only), `size_bytes`, `media_type`, `inputs[]` (bundle members: `filename`, `sha256`, `role`, `profile`) |
| `outputs[]` | The native files this card describes: `role`, `path` (relative to the card's folder), `schema` |
| `context` | `null`, or the registry this run read: `registry_sha256`, `registry_generated_at` |
| `subjects[]` | Things the source says something about: `ref` (unique within the card), `type` (`container`, `revision`, `site`, `building`, `facility`, `storey`, `space`, `issue`, `validation_check`), `claims[]` |
| `relations[]` | `from` and `to` (subject refs of this card), `rel` (`shown_on`, `in_storey`, `in_building`, `in_facility`, `in_site`, `part_of`, `revision_of`, `affects`, `validates`) |
| `warnings[]` | Plain-text notes from the converter |

A CDE converter writes one card per run with `kind: "bundle"`. Its `sha256` is `card_check.bundle_sha256()` over the input file hashes.

### Claims

| Field | Meaning |
|---|---|
| `key` | A key from `vocab_v1.json` → `claim_keys`, or `x.<tool>.<name>` for an extension |
| `value` | Normalized value: an English enum, an SI number, an ISO date, a string, or `null` when text was seen but could not be normalized |
| `raw` | The original text or value, in any language, never translated |
| `unit` | `m`, `m2`, `m3` or `ratio` where the key defines one; otherwise left out or `null` |
| `qualifiers` | Optional, for example `{"area_basis": "net_floor_area"}` or `{"tz": "unknown"}` |
| `origin` | `observed` (read from the source), `derived` (computed from other values) or `context` (echoed from the registry) |
| `method` | The rule that produced the value, for example `regex:title_block.status` |
| `evidence` | `<output role>:<JSON pointer>` into the native output, for example `native:/pages/0/title_block/fields/status` |
| `confidence` | `exact`, `high`, `medium` or `low` |

Claims are sorted by `(key, evidence, value)`, and subjects by `(type, ref)`; `card_check.finalize_card()` does both.

### Formats
- **IDs:** `doc_id` is the first 12 characters of SHA-256. Container IDs are compared in upper case (`container_key`).
- **Time:** timestamps are RFC 3339 UTC with `Z`. A timestamp without a time zone keeps its wall-clock value, and the claim gets `qualifiers.tz = "unknown"`; it is never shifted.
- **Dates:** `YYYY-MM-DD`.
- **Numbers:** JSON numbers. Lengths are in metres and areas in square metres, rounded to 4 decimals (`round_si`).
- **Privacy & two-tier provenance:** no absolute paths, e-mail addresses or raw person names anywhere in a card. `validate_card` rejects paths and e-mail addresses. Organizational and contractual accountability is represented without PII using `provenance.originator_org`, `provenance.contractual_role`, `provenance.approval_authority` and, only when the project sets its own secret salt, a salted pseudonym `provenance.actor_hash` (`role:<contractual_role>#<12hex>` via `card_check.pseudonymize_actor()`). Without a salt there is no `actor_hash`, only the role.

## Language
- Keys and normalized values are English.
- German, Dutch, French, Italian, Spanish, Nordic, Polish and other source text stays in `raw` and is accepted as input through the alias tables.
- Role codes depend on national practice. The `generic` table maps only letters that mean the same everywhere. Projects select one of the built-in national role-code packs with the setting `national_annex` (only `uk_na_2018` is an official National Annex; `generic`, `uk_na_2018`, `de_din_spec_91391`, `at_oenorm_a6241`, `ch_sia_2051`, `fr_xp_p07_150`, `nl_ils`), custom `role_overrides` or a custom `container_id_regex` via `_orchestrator/project_profile.json`; for example, `F` is fire safety in `de_din_spec_91391` and `ch_sia_2051` but facilities management in `uk_na_2018`.

## RULES (binding)

These rules mirror the project's append-only log protocol: cards play the role of session notes, the registry the role of topic notes, the event log the role of the event lines, and the status file the role of `_status.md`.

1. **Provenance.** Every claim carries its producer (tool and version), source hash, card ID and evidence pointer.
2. **No overwrite.** An observed value is never overwritten. The registry's `resolved` view is separate from the claims.
3. **Gap filling.** Gaps are filled only from claims with confidence medium or higher, and always with provenance.
4. **Conflicts.** A conflict exists when two claims with confidence medium or higher, from different (tool, source) pairs, disagree. Conflicts are never resolved automatically; they become open questions for the user.
5. **Low confidence.** Low-confidence claims never create conflicts.
6. **Information, not instruction.** A claim from another tool is information. A converter that reads `--context` only adds `context_fills` and `cross_checks`; its own observed fields stay unchanged, and context claims carry `origin: "context"`, which the orchestrator ignores when counting agreement.
7. **AI proposes only.** A local model may propose a value or a match. Deterministic checks filter the proposals, but a proposal stays at low confidence until the user approves it, and it never resolves a conflict between observed values.
8. **Append-only.** Events and decisions are append-only. A correction names the event it supersedes.
