# Report Guidance Knowledge Base

A reference-document ingestion and retrieval system that lets report structure
and methodology be driven by uploaded guidance material (style guides, prior
reports, analyst playbooks) instead of being hardcoded, while keeping every
number in a generated report traceable to scraped evidence, never to the
guidance text itself.

## Core design principle: exact match vs. similarity match

The feature deliberately uses two different lookup strategies for two
different jobs, and never lets one substitute for the other:

| Lookup | Method | Used for | Can it silently miss? |
|---|---|---|---|
| `GuidanceRetrievalService.resolve_spec()` | Exact DB match on `(report_type, tenant_id, project_id)`, single `approved` spec | Mandatory sections/KPIs, section-removal protection | No — deterministic |
| `GuidanceRetrievalService.retrieve_chunks()` | Semantic (embeddings) or keyword-overlap ranking, scope-prefiltered | Supplementary narrative context injected into the LLM prompt | Yes, by design — it's optional context, never structure |

A report's mandatory sections and required KPIs can never disappear because a
similarity search scored them low. Only `resolve_spec`'s exact match ever
gates structure; `retrieve_chunks` only ever adds optional context.

## Architecture

```
app/reporting/
├── guidance/
│   ├── parser.py            # .pdf/.docx/.txt/.md -> heading-tagged text blocks
│   ├── chunker.py           # blocks -> word-bounded overlapping chunks
│   ├── spec_extractor.py    # chunks -> draft spec (sections, KPIs, methodology) via LLM chain
│   ├── embedding_client.py  # pluggable embed_texts() (ollama default, gemini optional) + cosine_similarity()
│   └── retrieval_service.py # GuidanceRetrievalService (exact spec lookup + chunk retrieval)
├── repositories/
│   └── guidance_repository.py   # GuidanceDocumentRepository / GuidanceSpecRepository / GuidanceChunkRepository
├── schemas/
│   └── report_guidance.py       # GuidanceDocumentStatus / GuidanceSpecStatus enums, API DTOs
├── services/
│   ├── guidance_service.py      # upload/ingest/approve orchestration, stale-document safeguard, reembed()/trigger_reembed()
│   ├── report_service.py        # _apply_mandatory_guidance(), _guidance_context() (consumer)
│   └── section_catalog_service.py  # build_module() confidence/related_modules/guidance_references (consumer)
├── workers/
│   └── guidance_tasks.py        # Celery tasks: run_guidance_ingestion_task, run_guidance_reembed_task
└── api/
    └── guidance_routes.py       # /reports/guidance/* REST endpoints (+ /reembed)

app/reporting/llm/
├── groq_provider.py              # optional OpenAI-compatible reasoning/generation adapter (off by default)
└── factory.py                    # registers "groq" alongside gemini/ollama/openrouter (never auto-chained)

frontend/src/
├── api/guidance.js               # upload/list/get/approve/reembed wrappers
├── pages/ReportGuidance.jsx       # upload form, documents table (+ re-embed button), spec review/approve UI
└── components/
    ├── Badge.jsx                 # guidance status styling (parsing/ready/draft/approved/deprecated)
    └── AddModuleModal.jsx        # surfaces confidence/related_modules/guidance_references
```

### Data model (3 new MongoDB collections)

- **`report_guidance_documents`** — one row per uploaded file: `tenant_id`,
  `project_id`, `report_type`, `filename`, `content_hash` (sha256, used for
  upload dedupe), `storage_path`, `status`
  (`pending → parsing → ready|failed`), `error`.
- **`report_guidance_chunks`** — one row per chunk of a parsed document:
  `document_id`, scope fields, `heading_path`, `text`, `chunk_index`,
  `embedding` (`list[float] | None` — `None` when no embedding model is
  available), `embedding_model` / `embedding_dimensions` (the exact model id
  and vector width the embedding was produced with — **never just assumed
  current**). Semantic ranking only ever compares vectors whose
  `embedding_model`/`embedding_dimensions` match the *currently configured*
  `guidance_embedding_model`/`guidance_embedding_dimensions`; a chunk embedded
  by a since-replaced model is treated as unembedded (falls through to the
  keyword ranking) rather than being compared against incompatible vectors.
  `GuidanceService.reembed()` (see Model Lifecycle below) backfills exactly
  this set.
- **`report_guidance_specs`** — one row per drafted/approved spec version:
  `document_id`, scope fields, `version` (auto-incremented per scope),
  `status` (`draft → approved`, or `deprecated`), `sections` (each with
  `name`, `required: bool`, `handler_id: str | None`), `kpi_definitions`,
  `methodology_notes`, `approved_at`.

Only one spec per `(report_type, tenant_id, project_id)` scope can be
`approved` at a time — enforced in `GuidanceSpecRepository.approve()`
(deprecates the prior approved version before activating the new one).

### Lifecycle

```
upload (hash-deduped) ──> pending ──> parsing ──> ready ──(spec drafted)──> [reviewed]
                                           │
                                           └──> failed (parse/LLM error, or stale past
                                                guidance_stuck_after_minutes with no
                                                worker having picked it up)

spec: draft ──approve──> approved ──(a later version approved)──> deprecated
```

### Consumption points (how guidance actually affects a report)

1. **`ReportService._apply_mandatory_guidance()`** (`report_service.py:109`) —
   on report creation, resolves the approved spec for the request's scope and
   force-includes any catalog section whose `handler` matches a
   `required=True` spec section's `handler_id`, even if the user's chosen
   section list omitted it.
2. **`SectionCatalogService._ensure_removable()`** (`section_catalog_service.py:509`) —
   blocks removing a section from a report's config if its `handler` backs a
   mandatory guidance entry for that scope's approved spec, raising
   `ReportCatalogValidationError`.
3. **`ReportService._guidance_context()`** (`report_service.py:132`) — at
   generation time, resolves the approved spec (for `kpi_definitions` /
   `methodology_notes`) and calls `retrieve_chunks()` (for
   `supplementary_guidance`), threaded into `PromptManager.build_context(...,
   guidance_context=...)`. `prompt_manager.py`'s `_ANALYST_SYSTEM_PRINCIPLES`
   explicitly instructs the LLM that guidance describes *how* to report, and
   is never a source of facts — verified during testing that generated
   insights never echo guidance example text/numbers, only computed metrics.
4. **`SectionCatalogService.build_module()`** (`section_catalog_service.py:144,
   291-351`) — AI-assisted module/section creation now additionally returns:
   - `confidence` (`high`/`medium`/`low`, via `placement.confidence_label()`)
   - `related_modules` (existing same-category modules ranked by word
     overlap, for duplicate-avoidance)
   - `guidance_references` (approved guidance section names whose vocabulary
     overlaps the module's words, via `_guidance_references()`), domain-wide
     (`approved_specs_for_domain()`), not scope-exact — a placement *hint*,
     never a source of facts or a gate.

## Configuration

All settings live in `app/core/config.py` under "Report Guidance Knowledge
Base":

| Setting | Default | Controls |
|---|---|---|
| `guidance_kb_enabled` | `False` | Master feature flag. Off by default — report generation behavior is completely unaffected until an approved spec actually exists for a scope. Every guidance entry point (`resolve_spec`, `retrieve_chunks`, `approved_specs_for_domain`) short-circuits to empty/`None` when this is `False`. |
| `guidance_upload_dir` | `local_data/guidance/raw` | Where uploaded source files are stored on disk. |
| `guidance_max_file_mb` | `20` | Upload size limit. |
| `guidance_allowed_extensions` | `.pdf, .docx, .txt, .md` | Accepted upload types. |
| `guidance_chunk_words` / `guidance_chunk_overlap_words` | `320` / `40` | Chunking granularity for retrieval. |
| `guidance_embedding_provider` | `"ollama"` | `"ollama"` (local/self-hosted, no per-call cost) or `"gemini"` (reuses `gemini_api_key`, only works if that key's account has a model supporting `embedContent` — see Model/Token Usage). |
| `guidance_embedding_model` | `"qwen3-embedding:0.6b"` | Model id/tag for the selected provider. For `ollama`, an Ollama model tag (`qwen3-embedding:0.6b` or `qwen3-embedding:4b`, see Model Lifecycle). For `gemini`, a Gemini model id. |
| `guidance_embedding_dimensions` | `1024` | Must match the configured model's actual output width (0.6B is 1024-dim, 4B is 2560-dim). Retrieval drops any chunk embedding stamped with a different value — update this alongside `guidance_embedding_model` and re-run the backfill (Model Lifecycle). |
| `guidance_embedding_base_url` | `http://localhost:11434` | Ollama endpoint (ignored for the `gemini` provider, which uses `gemini_base_url`). |
| `guidance_embedding_timeout` | `60` | Per-request timeout (seconds) for the embedding call — separate from `llm_timeout` since embedding a full batch of chunks on CPU-only hardware can legitimately take longer than one generation call. |
| `guidance_embedding_batch_size` | `16` | Texts per embedding HTTP call. Lower this on constrained hardware if a batch call times out. |
| `guidance_embedding_query_instruction` | `""` (empty) | Qwen3-Embedding's documented instruction-tuned query prefix. Left **disabled** by default — measured directly against this model through Ollama (see Model Lifecycle): applying it *lowered* retrieval relevance in every test, likely because Ollama's bundled template doesn't special-case an appended instruction segment the way the official SentenceTransformers/vLLM integration does. Configurable, not removed, in case a future Ollama template version changes this — re-measure before re-enabling. |
| `guidance_retrieval_top_k` | `8` | Max chunks returned by `retrieve_chunks()`, either ranking mode. |
| `guidance_retrieval_min_score` | `0.55` | Semantic-mode cosine-similarity cutoff (keyword mode has no score floor — overlap count only). |
| `guidance_semantic_retrieval_enabled` | `True` | Off switch for the embedding call itself (both at ingestion and at retrieval). Lets semantic retrieval be disabled without a code change, and resumes automatically once a working provider/model is configured. Keyword fallback covers retrieval either way. |
| `guidance_stuck_after_minutes` | `15` | A document still `pending`/`parsing` past this age (no worker ever finished it) is flipped to `failed` with an actionable error, checked lazily on every read — no Celery beat dependency. |

Related, pre-existing settings this feature depends on but doesn't own:
`job_executor` (`inline` vs `celery` — governs whether ingestion runs
in-process or is dispatched to a worker), `celery_broker_url` /
`celery_result_backend`, `llm_provider` / `gemini_api_key` (shared LLM
provider chain, see below), and the new optional `groq_api_key` /
`groq_model` / `groq_base_url` (see Groq section below).

## Deployment workflow

### Celery queues — app-specific names (production fix, this phase)

`app/workers/celery_app.py` now sets `task_default_queue="wde_default"` and
routes maintenance-type tasks (`jobs.recover_stuck_jobs`, `ops.*`,
`captcha.*`, `news.*`, and this feature's own
`reporting.ingest_guidance_document`) to `wde_maintenance` — both renamed
from Celery's generic `celery`/`maintenance` defaults.

This was a real, reproduced production incident during verification, not a
defensive guess: a shared Redis broker already had 5 unrelated live worker
nodes connected on the generic `maintenance` queue name; one of them silently
grabbed and dropped a guidance-ingestion task (it didn't have that task
registered), leaving the document stuck at `pending` with zero error logged
anywhere. Renaming to app-specific queue names means no other
app/checkout/stale-code worker sharing the same Redis instance can ever
consume this app's tasks, regardless of how many other nodes share the
broker's db 0. Verified fixed live, with the same 5 other nodes still
connected on the old queue names.

`docker-compose.yml` and `README.md` worker-launch commands were updated
accordingly:

```
celery -A app.workers.celery_app worker --loglevel=info -Q wde_default,wde_maintenance
```

A worker consuming `wde_default` (or `wde_maintenance`, since every
`docker-compose.yml` replica consumes both) must be running for guidance
ingestion to process at all when `job_executor=celery` (the configured
default) — this is not optional infrastructure, it's a hard dependency, the
same as it already was for scrape jobs and reports. The new
`guidance_stuck_after_minutes` safeguard mitigates the *symptom* (a document
that would otherwise stay silently `pending` forever now surfaces as
`failed` with a clear message after 15 minutes) but does not remove the
dependency on a worker actually running.

### Startup / no special provisioning (Mongo/Redis/worker)

No new external service, container, or schema migration is required beyond
what the repo's existing `docker-compose.yml` already provisions (Mongo,
Redis, the worker/beat services). The three new Mongo collections are
created implicitly on first write, same as every other collection in this
codebase. Enabling the feature in an environment is just:

1. Set `guidance_kb_enabled=true` (env var or `.env` — left `False` in every
   persisted config in this repo; this is a genuine feature flag, not a demo
   toggle, since mandatory-section enforcement and generation-time grounding
   should only activate once guidance content actually exists for a scope).
2. Ensure a worker is running on `wde_default`/`wde_maintenance` (or set
   `job_executor=inline` for a single-process deployment).
3. Stand up the local embedding runtime (below), or set
   `guidance_embedding_provider=gemini` if your Gemini key supports
   `embedContent`.
4. Upload documents, review the drafted spec, patch in real catalog
   `handler_id`s for sections that must be mandatory (see Limitations —
   no UI for this yet), and approve.

### Local embedding runtime setup (Ollama + Qwen3-Embedding)

The default provider is a local [Ollama](https://ollama.com) instance — no
account, no API key, no data ever leaves the machine/VM it runs on:

```bash
# 1. Install Ollama (see ollama.com for your OS), then start the server:
ollama serve   # listens on http://localhost:11434 by default

# 2. Pull the embedding model (one-time; ~639 MB):
ollama pull qwen3-embedding:0.6b

# 3. Confirm it answers the embed endpoint this feature calls:
curl http://localhost:11434/api/embed -d '{"model":"qwen3-embedding:0.6b","input":["hello"]}'
```

For a multi-replica deployment (the `docker-compose.yml` `worker` service
runs 4 replicas), point every worker at **one shared** Ollama instance
(`guidance_embedding_base_url=http://<ollama-host>:11434`) rather than
running a separate model copy per worker container — the model's RAM
footprint (≈1.2 GB for 0.6B) is per Ollama process, not per caller.

## Model lifecycle

### Model selection: measured, not assumed

Per the explicit requirement behind this work, the primary candidate
(`Qwen3-Embedding-4B`) was pulled and benchmarked on this project's actual
reference hardware before picking a default — **not assumed to fit**:

**Hardware**: Intel i5-1335U (10 cores / 12 threads), 16 GB RAM, Intel UHD
integrated graphics only (no discrete GPU/CUDA) — CPU-only inference.

| Model | Dim | RAM resident (`ollama ps`) | Cold load | Warm single 320-word chunk | Batch-of-8 320-word chunks |
|---|---|---|---|---|---|
| `qwen3-embedding:0.6b` | 1024 | 1.2 GB | ~2s | ~4.3s compute (~6.5s incl. network) | ~37s (~4.6s/chunk) |
| `qwen3-embedding:4b` | 2560 | 3.5 GB | ~15.4s | ~22.6s compute | ~130.5s (~16.3s/chunk) |

Both models load, run, and produce correct, finite, properly-dimensioned
vectors — the 4B model is **not broken**, just **markedly slower** (roughly
3.5-5x per chunk) and **~3x the resident RAM** on CPU-only hardware. A
typical guidance document (tens of chunks) ingests in well under two minutes
on 0.6B; the same document on 4B can take five-plus minutes. A single
retrieval-time query embedding (once per report generation, not per section)
adds ~5s on 0.6B versus ~20-25s on 4B.

**Decision**: `guidance_embedding_model` defaults to `qwen3-embedding:0.6b`
as the practical choice for this hardware tier. `qwen3-embedding:4b` remains
fully supported and selectable via config — it is not removed or hidden —
for deployments with faster CPUs, more cores, or a GPU-accelerated Ollama
build. Re-benchmark on the target hardware before switching; do not assume
these numbers transfer to different hardware.

### Query-instruction formatting: measured, and disabled by default

Qwen3-Embedding's documentation recommends prepending queries (never
documents) with an instruction line
(`"Instruct: Given a search query, retrieve relevant passages that answer
the query\nQuery: {text}"`). Tested directly against the 0.6B model through
Ollama's `/api/embed` endpoint — 4 paraphrased real queries against a real
guidance chunk, cosine similarity with vs. without the prefix:

| Query (paraphrased, no literal word overlap with the chunk) | With instruction prefix | Without (plain text) |
|---|---|---|
| "how should duplicate reviews be handled" | 0.498 | **0.730** |
| "What is the rule for giving more weight to complaints that happened recently?" | 0.549 | **0.664** |
| "duplicate reviews excluded" | 0.483 | **0.715** |
| "recency weighting for complaints" | 0.623 | **0.794** |

The prefix *lowered* similarity in all four cases, by 0.13-0.23 — enough to
push 3 of 4 below the `guidance_retrieval_min_score=0.55` cutoff and
silently drop a genuinely relevant result. Most likely cause: Ollama's
bundled modelfile template for this model doesn't apply the same
instruction/chat-template separation the official Qwen3-Embedding
SentenceTransformers/vLLM integration uses, so the prefix is embedded as
plain extra text rather than a distinguished instruction segment.
`guidance_embedding_query_instruction` therefore **defaults to empty**
(disabled). It remains configurable, not deleted, in case a future Ollama
release changes this — re-measure with the same method before re-enabling.

### Switching models / re-embedding existing chunks (backfill)

Changing `guidance_embedding_model` (e.g. 0.6B → 4B) does **not** retroactively
re-embed existing chunks, and retrieval will not compare old vectors against
the new model's vectors (see the chunk schema note above) — it will simply
treat them as unembedded until backfilled:

```bash
# All scopes:
curl -X POST http://localhost:8000/api/v1/reports/guidance/reembed

# One scope only:
curl -X POST "http://localhost:8000/api/v1/reports/guidance/reembed?tenant_id=...&project_id=...&report_type=..."
```

Also available as a button ("Re-embed guidance") on the Report Guidance page.
`GuidanceService.reembed()` is **idempotent**: it only touches chunks with no
embedding yet or one stamped with a different model/dimensions than
currently configured; re-running it with nothing stale is a no-op
(`{"checked": N, "updated": 0, ...}`). It never deletes or re-drafts a
document or spec — only updates each stale chunk's own embedding fields.
Verified directly: ran once with nothing stale (no-op), forced one chunk
stale by stamping a different model/dimensions, re-ran (exactly that one
chunk updated), ran a third time (no-op again), and confirmed the scope's
specs were untouched throughout.

### Rollback

Setting `guidance_semantic_retrieval_enabled=false` (or stopping/removing
the Ollama instance) immediately and safely falls back to keyword-overlap
retrieval for every scope — no embedding call is attempted, no error
surfaces to the user, mandatory-section enforcement and exact-match spec
resolution are entirely unaffected (they never depended on embeddings).
Reverting `guidance_embedding_provider`/`_model`/`_dimensions` to any prior
value is likewise safe: existing chunks keep whatever vectors they already
have, and retrieval simply resumes comparing against chunks that match the
now-current (reverted) configuration — nothing needs to be deleted. Setting
`guidance_kb_enabled=false` fully disables the entire feature (ingestion,
mandatory enforcement, generation-time grounding) with no other change.

## Model / token usage

No new LLM provider, API key, or billing account was introduced for
*generation*. Everything reuses the already-configured provider chain
(`app/reporting/llm/factory.py` — primary provider from
`llm_provider`/`gemini_api_key` (still `gemini`, unchanged default),
OpenRouter as an automatic secondary if configured, deterministic narrator
as the ultimate fallback).

- **`extract_spec_draft()`** (`guidance/spec_extractor.py`) — one LLM call
  per uploaded document, through the same provider chain used for report
  narrative generation. Drafts `sections`/`kpi_definitions`/
  `methodology_notes` from the parsed document's text blocks. Unchanged this
  phase.
- **`embed_texts()`** (`guidance/embedding_client.py`) — now a pluggable
  provider (`guidance_embedding_provider`):
  - **`ollama` (default)**: `POST {guidance_embedding_base_url}/api/embed`,
    batched at `guidance_embedding_batch_size=16` texts per call. **Runs
    entirely locally** — no per-call cost, no external network call, no
    document text ever leaves the machine running Ollama. Verified working
    end to end with real vectors (see Verification results below).
  - **`gemini` (optional)**: unchanged `v1beta/models/{model}:batchEmbedContents`
    call, now passing `taskType: RETRIEVAL_QUERY`/`RETRIEVAL_DOCUMENT`. Still
    **unavailable** with the project's configured Gemini key: a live
    `ListModels` call earlier in this effort enumerated 50 available models
    and found zero supporting `embedContent` under this key/API version —
    an environment/key limitation, not a code defect. Caught explicitly by
    `run_ingestion()`/`retrieve_chunks()`, which store `embedding: None` and
    fall back to keyword ranking; no retries beyond the normal bounded
    retry policy, no cost incurred beyond the failed call itself.
  - Both paths validate every vector before storing or ranking with it
    (finite, non-zero, correct `guidance_embedding_dimensions`) — a bad
    vector raises `LLMError` (bounded failure, same contract as before)
    rather than silently corrupting a similarity ranking.
  - Called once per document at ingestion time (all chunks, batched) and
    once per retrieval call (a single query embedding, not once per
    section — `_guidance_context()` is called once per report generation).
- **Groq (optional, generation-only, not wired into this feature's
  retrieval)**: `app/reporting/llm/groq_provider.py` adds `openai/gpt-oss-120b`
  (configurable via `groq_model`) as a selectable provider, OpenAI-compatible
  chat completions, `response_format: json_object`. **Never auto-chained** —
  `get_provider_chain()` only ever auto-adds OpenRouter as a secondary; Groq
  is only used if `llm_provider` is explicitly set to `"groq"` for a
  deployment (or per-report via `ReportRequest.llm_provider`).

  **Verified live** once a key was configured, using synthetic/non-sensitive
  prompts only (no real guidance/review content sent):
  - **Model catalog**: `GET /models` on the configured key confirmed
    `openai/gpt-oss-120b` is present (11 models available total, including
    `openai/gpt-oss-20b` and `openai/gpt-oss-safeguard-20b`).
  - **Structured-output support**: a synthetic prompt built the same way
    `prompt_manager.render()`/`render_library()` build real prompts (the
    full `SectionInsightOut` JSON schema dumped into the prompt text) came
    back as valid JSON that passed `SectionInsightOut.model_validate()`
    without modification — the same validation real section generation
    uses. An earlier, looser test prompt (no schema dump, just a
    description) produced JSON that did *not* match the nested shape — the
    schema must be given explicitly in the prompt for reliable structure,
    exactly as the existing `render()`/`render_library()` functions already
    do for every provider, so no prompt changes were needed.
  - **Free-tier limits** (this key, at evaluation time, from the response's
    `x-ratelimit-*` headers): 100 requests and 8,000 tokens per rate-limit
    window. This caps real-world report volume on the free tier — size
    expected usage against it (a multi-section report can be several
    requests) before relying on Groq for production volume; re-check these
    headers periodically since tier/limits can change.
- **Prompt-size impact on report generation** — `_guidance_context()` adds a
  `"guidance"` key to the generation prompt only when an approved spec
  exists for the scope. `kpi_definitions` + `methodology_notes` are
  typically small (a few hundred words). `supplementary_guidance` (retrieved
  chunks) worst case is `guidance_retrieval_top_k=8` chunks ×
  `guidance_chunk_words=320` words each (~2,500 words / ~3,300 tokens) added
  to the prompt — the same ceiling whether chunks came from semantic or
  keyword ranking.

## Remaining limitations

1. **Gemini embeddings remain unavailable** with the current Gemini API key
   (no model supports `embedContent`) — not a blocker, since the default
   provider is now local Ollama, which **is** verified working with real
   vectors (see below). The `gemini` embedding provider path is implemented
   and will work automatically once a key with a supported model is
   configured, with no code change.
2. **Local embeddings require Ollama running and reachable.** If it's down
   or unreachable, `embed_texts` raises a bounded `LLMError` after retries
   (verified: ~11s of backoff, then a clean failure) and retrieval falls
   back to keyword overlap — correct behavior, but it does mean the
   deployment now has one more runtime dependency to keep up alongside
   Mongo/Redis/the Celery worker.
3. **Keyword fallback has no stopword filtering.** `_rank_keyword()`'s
   term-overlap score can include trivial shared words (e.g. "is", "the"),
   so a nonzero keyword score does not always mean a strongly relevant
   match — semantic ranking (when the embedding runtime is up) is the more
   reliable supplementary signal; keyword is a stopgap, not equivalent
   quality. (Pre-existing to this phase; not modified, per instruction to
   retain the existing fallback as-is.)
4. **No UI/API path to link a drafted spec section to a real catalog
   `handler_id` yet.** Mandatory-section enforcement depends on a section's
   `handler_id` matching an entry in `app/reporting/catalog/handlers.py`'s
   `HANDLERS` registry, but the LLM-drafted spec can't know internal handler
   ids — this is currently a manual operational step (direct DB patch during
   verification in this repo). Worth a follow-up: either an admin UI
   dropdown of available handlers on the spec-review page, or an LLM pass
   that maps drafted section names to handler ids using the existing handler
   registry as its vocabulary.
5. **No authentication layer** (pre-existing, whole-app decision, not
   specific to this feature) — `tenant_id`/`project_id` are scoping fields
   used for data isolation, not identity/authorization boundaries.
6. **Report generation itself has no equivalent staleness safeguard.** The
   `guidance_stuck_after_minutes` check covers guidance ingestion
   specifically; a report stuck in a non-terminal state with no worker
   available has no analogous lazy-reconcile safeguard (reports do have the
   pre-existing, differently-scoped `reconcile_orphaned_jobs()` for
   `job_executor=inline` restarts, and `recover_stuck_jobs()` for
   queued/heartbeat timeouts under `job_executor=celery` — neither covers
   "no worker was ever running" the way the guidance safeguard does). Worth
   flagging as an asymmetry, not urgent.
7. **Groq's free tier is rate-limited to 100 requests / 8,000 tokens per
   window** (see Model/Token Usage) — fine for evaluation and light use, a
   real constraint for production-volume report generation. It also still
   defaults to off: enabling it for real traffic requires explicitly setting
   `llm_provider=groq` (or per-report), which is a deliberate choice this
   phase deferred to the operator, not something this change does on its
   own.
8. **No automated test coverage was added for this feature**, per explicit,
   repeated instruction across this effort. All functional verification was
   ad-hoc (real Ollama vectors, a real Celery worker and dispatch, real
   report generation through the configured Gemini provider, direct Mongo
   inspection) and has been fully cleaned up — no test artifacts, scratch
   documents, or leftover data remain in the repo, its databases, or its
   Redis queues.

## Verification results (this phase)

All performed with real local embeddings (Ollama `qwen3-embedding:0.6b`,
1024-dim) and synthetic, non-sensitive guidance text — no real client
documents were sent anywhere:

- **Ingestion with real vectors**: uploaded two guidance documents under two
  distinct tenant scopes; both ingested in 2-4s, chunks stored with
  `embedding_model=qwen3-embedding:0.6b`, `embedding_dimensions=1024`,
  actual vector length 1024.
- **Cross-tenant isolation**: `retrieve_chunks()` for tenant A never
  returned tenant B's content and vice versa (explicit substring leak check,
  confirmed `False`) — scope prefiltering happens before any ranking, in
  both the semantic and keyword code paths.
- **Paraphrase retrieval**: a query sharing zero literal keywords with the
  target passage's wording ("how should duplicate reviews be handled" vs.
  the chunk's actual text, which never uses the word "duplicate reviews"
  verbatim in that phrasing) scored 0.730 cosine similarity and was
  correctly retrieved as `"match": "semantic"`, chunk id returned for
  traceability.
- **Vector validation**: a real embedding call's output was confirmed
  1024-dimensional, fully finite, non-zero.
- **Idempotent re-embed/backfill**: run #1 on fully-current chunks reported
  `checked=0, updated=0`; one chunk was then force-stamped with a fake
  stale model/dimensions; run #2 reported `checked=1, updated=1` and the
  chunk's stamp was corrected; run #3 reported `checked=0, updated=0` again;
  the scope's spec record was confirmed untouched throughout.
- **Provider-failure behavior**: pointed `guidance_embedding_base_url` at an
  unreachable port — `embed_texts` retried per the normal bounded-retry
  policy (~11s total backoff) and raised a clean `LLMError`, no crash.
- **Celery queue routing, live**: started a real worker on
  `-Q wde_default,wde_maintenance` against the project's actual shared Redis
  broker (with its other long-running worker nodes still connected,
  untouched); dispatched `reporting.reembed_guidance_chunks` via `.delay()`
  in `job_executor=celery` mode; the worker picked it up, executed, and
  returned the correct result — confirming the new task is registered and
  correctly routed on the app-specific queues established in the prior
  phase.
- **Real end-to-end report generation**: using a fully isolated synthetic
  tenant/project with its own small synthetic review/product fixture (never
  touching the project's real scraped data) — uploaded guidance requiring a
  Complaint Analysis section, patched in the real `complaint_analysis`
  handler id, approved the spec; created a report **explicitly excluding**
  `complaint_analysis` from `include_sections`; confirmed mandatory-guidance
  enforcement force-included it anyway; confirmed attempting to remove it
  from the report's config was rejected with
  `ReportCatalogValidationError`; ran the report for real against the
  configured Gemini provider (unchanged default) with the new
  Ollama-backed `_guidance_context()` supplying real `supplementary_guidance`
  (one chunk, `"match": "semantic"`, score 0.667, real chunk id); the report
  reached `COMPLETED`; a guidance-example-leakage check (the guidance
  document's own invented KPI name and phrasing) found zero matches in the
  generated prose. All synthetic fixture data, guidance records, and the one
  test report were deleted by exact id afterward; the project's real 74
  reviews / 100 products were confirmed untouched throughout.
- **Regression suite**: `python -m pytest -q` — 112/112 passed after every
  change in this phase, same as the baseline before it. Frontend
  (`npm run build`) builds cleanly with the new UI addition.

### Follow-up verification: live Groq generation in the real pipeline

Once the user supplied a real Groq API key, the full guidance + report
pipeline was re-run end to end with `llm_provider="groq"` set explicitly on
the report request (never the default), using the same isolated synthetic
tenant pattern as above:

- Guidance document ingested with real `qwen3-embedding:0.6b` vectors;
  paraphrased query ("What should we say first when covering true wireless
  earphone problems?", sharing no literal keywords with the guidance text)
  retrieved the correct chunk via `"match": "semantic"` at score 0.677.
- A synthetic report (`executive_summary` section, 6 synthetic reviews, 1
  synthetic product) was generated with Groq as the explicit provider. The
  first full-catalog run observed Groq's real free-tier **TPM (tokens per
  minute) limit** firing mid-report (`8000` TPM, not just the request-count
  limit noted earlier) after 1-2 sections; the existing bounded-retry +
  automatic chain-fallback to OpenRouter handled it exactly as designed, with
  no crash and no unhandled error. A narrower, single-section run completed
  cleanly via Groq alone (`HTTP 200`, no retry needed).
- The completed report stored `llm.provider = "groq:openai/gpt-oss-120b"`
  and a real generated insight: *"Three out of six reviews (50% of total)
  cite battery life lasting only two hours, all with negative sentiment,"*
  with `supporting_evidence_ids` pointing at the exact synthetic review ids
  that back the claim — confirming evidence-grounded, schema-validated
  output from Groq in the actual production code path (not a standalone API
  test).
- **Bug found and fixed**: `InsightService._provider_model()`
  (`app/reporting/services/insight_service.py`) had no `"groq"` entry in its
  provider-name-to-model lookup, so every Groq-generated insight and the
  report-level `llm.provider` label silently recorded `model=None` instead
  of `openai/gpt-oss-120b` (e.g. `llm.provider` read `"groq:None"`). Fixed by
  adding `"groq": settings.groq_model` to that mapping. This did not affect
  correctness of the generated content, only its own recorded provenance —
  but it would have made Groq-generated insights indistinguishable from a
  misconfigured provider in stored metadata. Re-verified after the fix:
  `llm.provider == "groq:openai/gpt-oss-120b"`.
- Full regression suite re-run after the fix: 112/112 passed. All synthetic
  fixture data (guidance document/chunks/spec, reviews, product, report,
  insights, summary) and the stray `local_data/guidance/raw/*.md` test
  upload files were deleted afterward.

## Files created

`app/reporting/guidance/{parser,chunker,spec_extractor,embedding_client,retrieval_service}.py`,
`app/reporting/repositories/guidance_repository.py`,
`app/reporting/schemas/report_guidance.py`,
`app/reporting/services/guidance_service.py`,
`app/reporting/workers/guidance_tasks.py`,
`app/reporting/api/guidance_routes.py`,
`app/reporting/llm/groq_provider.py`,
`frontend/src/api/guidance.js`, `frontend/src/pages/ReportGuidance.jsx`.

## Files modified

`app/core/config.py` (guidance settings block, including the pluggable
embedding-provider settings added this phase, and the `groq_*` settings),
`.env.example` (documented the new settings as commented defaults),
`app/workers/celery_app.py` (app-specific queue names, guidance task routes
including the new reembed task), `app/reporting/guidance/embedding_client.py`
(rewritten this phase: pluggable `ollama`/`gemini` provider, query/document
formatting, batch size, timeout, vector validation — `cosine_similarity()`
unchanged), `app/reporting/guidance/retrieval_service.py` (semantic
candidate filtering by current model/dimensions, `is_query=True` on the
retrieval-time embed call, `chunk_id` added to returned chunks),
`app/reporting/repositories/guidance_repository.py`
(`list_stale_embeddings()`, `set_embedding()`),
`app/reporting/services/guidance_service.py` (embedding model/dimensions
stamped per chunk, `reembed()`/`trigger_reembed()`),
`app/reporting/llm/factory.py` (registers `"groq"`),
`app/reporting/services/insight_service.py` (`_provider_model()` now maps
`"groq"` to `settings.groq_model` — found and fixed during the live Groq
verification pass; previously recorded `model=None` for Groq-generated
insights),
`app/reporting/services/report_service.py` (`_apply_mandatory_guidance`,
`_guidance_context`), `app/reporting/services/section_catalog_service.py`
(`build_module()` enrichment, `_ensure_removable()` guard),
`app/reporting/llm/prompt_manager.py` (`guidance` context key, analyst
system-principles rule), `app/reporting/api/routes.py` (guidance router
mount), `app/reporting/api/guidance_routes.py` (new `/reembed` endpoint),
`app/main.py` (router registration),
`frontend/src/{App.jsx,components/Sidebar.jsx,components/Badge.jsx,
components/AddModuleModal.jsx,api/client.js,api/guidance.js,
pages/ReportGuidance.jsx}` (route, nav, status badges, `postForm`,
confidence/related-modules/guidance-references display, re-embed button),
`docker-compose.yml` and `README.md` (worker queue names, from the prior
phase).
