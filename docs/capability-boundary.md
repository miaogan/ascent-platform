# Capability boundary

Ascent supports one runtime architecture: the fused stack. `code_learning` is the
learner application; NexusFlow owns identity, knowledge bases, document processing,
retrieval, models, sandbox execution, workflows, and long-term memory.

## Supported topologies

| Topology | Entry point | Status |
| --- | --- | --- |
| Fused single-node | `http://127.0.0.1:8080` | Supported |
| Fused local HA harness | `http://127.0.0.1:18080` | Supported |
| Standalone learner backend with local PostgreSQL/pgvector | none | Unsupported |
| Standalone learner backend with FAISS, SQLite vectors, or Milvus | none | Unsupported |
| Learner backend with local model fallback | none | Unsupported |

The files under `code_learning/legacy/` are historical migration references. They
are not referenced by the supported start scripts and must not be used to create a
second application stack.

The `alt-cunningham/` import uses the same fused AI boundary as the learner
application. In fused mode, text generation, embeddings, knowledge retrieval and
long-term memory are NexusFlow calls. Its media pipeline remains local. Legacy
model, embedding, retrieval and memory adapters are explicit development-mode
compatibility code and are never used as production fallbacks. The complete
contract is in
[Alt Cunningham and NexusFlow integration](alt-cunningham-nexusflow-integration.md).

## Required fused dependencies

- NexusFlow Gateway and authenticated RS256 identity.
- NexusFlow knowledge-base APIs backed by PostgreSQL, LlamaIndex, and Qdrant.
- Qdrant dense and sparse companion indexes. A dense KB without its sparse companion
  is a failed index, not a reason to scan and score documents in the application.
- The configured embedding service and, when reranking is requested, the configured
  reranker. Neither is replaced by a lower-quality ordering.
- NexusFlow LLM gateway or its configured model provider.
- NexusFlow speech-service and its configured ASR/TTS provider for offline voice
  capabilities.
- Shared Redis and PostgreSQL.
- NexusFlow long-term-memory agent for memory recall, extraction, listing, and
  deletion.

The Ascent Compose profiles set `MEMORY_STRICT=true`. Memory extraction requires the
configured LLM, recall requires the configured embedding service, and vectors require
Qdrant. Missing services produce an error instead of pgvector, lexical, in-memory, or
rule-based results.

Missing dependencies are deployment failures. They are not replaced with local
indexes, local vectors, cached success responses, rule-generated answers, or an
implicit lower-quality mode.

## Failure contract

Fused capability failures use the stable error envelope:

```json
{
  "error": {
    "code": "CAPABILITY_UNAVAILABLE",
    "message": "该能力当前不可用：...，请稍后重试",
    "retryable": true
  }
}
```

| Condition | Backend behavior | Learner UI behavior |
| --- | --- | --- |
| NexusFlow unreachable, timeout, or 5xx | `503 CAPABILITY_UNAVAILABLE`; no local call | Shows the Chinese unavailability message and retry hint |
| LlamaIndex or embedding service unavailable | NexusFlow fails the request; learner returns `503` | Does not show empty or degraded search results as success |
| Qdrant unavailable or no grounded evidence | RAG answer fails closed with `CAPABILITY_UNAVAILABLE` | Keeps the user on the page with an explicit retry message |
| Sparse companion index, reranker, or parent expansion fails | NexusFlow fails the search; no local BM25 or RRF-only substitute is returned | Shows the same explicit unavailability state |
| Optional graph route requested without LightRAG/LLM | NexusFlow returns `503`; no co-occurrence word graph is built | Shows that graph retrieval is unavailable |
| Missing or expired NexusFlow identity | `401 AUTH_REQUIRED` | Returns to sign-in |
| Local `/api/rag/rebuild` or `/api/rag/ingest` called | `503 CAPABILITY_UNAVAILABLE` | Local index controls are hidden |
| Long-term-memory read/write/delete fails | `503 CAPABILITY_UNAVAILABLE`; no local `taifu_memories` fallback | Shows an availability notice |
| Speech provider, object storage, or speech-service fails | `503 CAPABILITY_UNAVAILABLE`; no EdgeTTS, StubASR, silence, or local-model fallback | Shows that voice is unavailable and can be retried |
| Optional workflow/image/model capability is unconfigured | `503 CAPABILITY_UNAVAILABLE` | Shows an explicit unavailability notice |

## Retained code and why

- Historical retrieval unit tests and algorithms remain under explicitly
  `unsupported` test/module paths for migration comparison. They are not imported by
  the fused RAG router and optional FAISS/Milvus/LlamaIndex packages were removed
  from the learner production requirements.
- PostgreSQL still contains learner business tables and NexusFlow platform tables.
  `code_learning` no longer creates or seeds a second pgvector/RAG index in the fused
  profile.
- Local conversation summaries and product-owned assessment records remain local
  business state. User long-term memories are read and written through NexusFlow.
- The optional graph route is registered only with
  `QUERY_GRAPH_ROUTE_ENABLED=true`. It additionally requires a working LightRAG/LLM
  backend (`LLAMAINDEX_LIGHTRAG_ENABLED=true` and `LLAMAINDEX_LLM_*`). The historical
  co-occurrence graph remains isolated compatibility code and is not a fused fallback.

## Recovery

1. Restore the failed NexusFlow dependency and verify its health endpoint.
2. Check gateway search/chat and the Agent Hub memory endpoints.
3. Retry the learner request; the first successful request must originate from
   NexusFlow, never from a local fallback.
4. Do not reintroduce `NEXUSFLOW_ENABLED=false`, local vector mode, or local model
   configuration as an incident workaround.
