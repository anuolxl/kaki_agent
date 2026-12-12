# Stable request prefixes (Kaki 0.5)

This module owns the reusable request prefix across **main, understanding, curator and finalize** calls. It does not cache answers, bypass execution, change permissions or promise a service-side hit. `usage.cached_tokens` is the provider's observation; local fingerprint equality is a separate structural guarantee.

## Invariants and call order

`ContextEngine.prefix → assemble → remember_projection → RightCodeProvider.complete → wire_input(stable=True) → stable_tools → PrefixGuard.prepare → Responses API → PrefixGuard.commit → model_calls`.

1. Fixed identity and execution policy become the first `developer` input message. Top-level `instructions` is empty. No task text, timestamp, path, retrieved Skill, memory, working summary or recovery notice enters that fixed message.
2. Project/task data is attached **before the current canonical user message**, not prepended to all history. Summaries use that same tail location. Older task frames are restored exactly from independent `prompt.context` events. User text, model native output and tool observations are never rewritten for caching.
3. All currently permitted registered tools are sent in canonical name order with recursively sorted object keys. Lists and opaque native items are not reordered. Discovery still ranks metadata; it no longer changes the request's schema list in stable mode. Disabled tools, permission gates and protected branches still apply. The complete schema set counts against the window; insufficient fixed budget fails explicitly rather than silently dropping permissions or instructions.
4. Branch refresh, denial/hard-failure reminders, empty-response recovery and finalization append derived context after a closed message. They do not edit a previously sent tool result or replace the system prefix. Preflight clarification messages are included in the first main request, so they do not appear unexpectedly inside the next Turn's history.
5. Finalization sends the same schemas and `tool_choice="none"`. Its cache family is `main`; tools cannot execute in this stage.

Parallel tool observations are still committed as soon as each completes. Stable wire replay orders the complete result batch by the assistant's declared call order, so completion timing cannot reorder an old prefix on the next Turn. Native assistant items retain their exact order. Reminders are appended only after the complete batch, never between parallel results.
6. A new Turn resumes the last sent projection plus newer canonical messages. Previously paged exchanges/context are not silently inserted back. Full facts remain in SQLite/archives and can be retrieved. Under pressure old derived frames may be paged as complete blocks; user text and surviving opaque native items remain exact.
7. Local rebalancing and provider overflow use validated complete exchanges, archives and a named cache boundary. The old overflow path that rewrote tool text without considering reasoning is removed. `/compact` marks its explicit boundary for the next main request.
8. Before sending, the guard verifies an unchanged fixed header and append-only input within the scope. An unexplained change raises `ProviderError(category="prefix_drift")` before a network request. Named compaction boundaries allow input reconstruction, not a changed fixed header. Header changes require an explicit trusted `policy_change`/`capability_change` boundary or a new configured Runtime.

## Configuration

```json
{"promptCache":{"enabled":true,"strict":true,"sendKey":true}}
```

Defaults are all true; camelCase and snake_case are accepted. Existing config files need no migration. `enabled=false` selects the previous dynamic-system/deferred-schema behavior; persisted canonical messages are still unchanged. `strict=false` diagnoses drift without blocking; production defaults retain strict checks. `sendKey=false` keeps all local guarantees without sending a key. Existing nonempty environment precedence and provider config names remain unchanged.

The optional `prompt_cache_key` is deterministic over the workspace namespace, model, request family and static header/schema hash; it contains no raw path, task, credential, Turn ID or current time. It is stable across related requests and Runtime restarts. Unsupported-key errors use the provider's bounded optional-parameter fallback, never another model or endpoint. A one-attempt understanding call can fall back locally if its gateway rejects the new optional field before compatibility is learned. We do not automatically send retention/breakpoint/prewarm fields: Right Code support and billing for them are not assumed.

## Data structures, constructors and persistence

| Structure | Fields/defaults | Construction and consumers |
|---|---|---|
| PromptCacheOptions | enabled/strict/send_key=True | Config → context, tools, provider; JSON/env aliases |
| Message.prompt_context | dict before/after → list[str], default={} | assemble/append_context; projected by Store._messages; wire_input emits developer messages at these exact anchors; **excluded from Message.payload** |
| prompt.context event v1 | version=1,message_id,blocks required | Store._prompt_context validates session/message, append-only block history and no insertion after an assistant tool-call declaration; writes events only; replay in seq order |
| context_state.plan.cache_projection | version=1,message_ids,last_message_id,elided_tool_ids,paged_context_ids | remember_projection before request; assemble restores selection and existing projections, then includes newer source IDs; lists are bounded by the active window |
| Context metadata | current_user_id; paged_context_ids=[]; cache_boundary optional; manual_cache_boundary optional | assembly/pressure handling; original user remains protected even when clarification adds later user messages |
| PrefixGuard | namespace, 64 bounded per-scope baselines and 64 family/model header hashes | Provider owns it; hashes only, not full plaintext; runtime restart is locally cold but sends the same deterministic key and restored frames |
| model_calls.metadata.prompt_cache | version,family,static_hash,tools_hash,cache_key,relation,shared_input_items,input_items,boundary | every actual Provider attempt; relation=cold/identical/append/reset; boundary is only set for a reset |
| model_calls.metadata.cache_key_sent | bool | actual optional-key inclusion; omitted_parameters explains compatibility fallback |

SQLite stays schema3: only new event payloads/context JSON and diagnostic metadata, no new columns. Old records default to no derived context. Raw `messages.payload`, call IDs and native reasoning remain exact. Rolling back the application ignores these derived events while retaining original source facts; back up state before operational rollback as usual. Old archive JSON remains readable; new archives also capture the derived projection fields.

## Stable versus changing parts

| Request family | Stable prefix | Changing suffix and scope |
|---|---|---|
| main | model + permitted schema catalog + identity/policy developer message | exact saved history, current task frame/user and appended complete exchanges; scope=session |
| understanding.intent | Intent schema + constant intent instruction | real task/history and append-only repair hints; scope=Turn; independent max 3 attempts |
| understanding.rewrite | QueryPlan schema + constant rewrite instruction | real task/history and append-only repair hints; scope=Turn; independent max 3 attempts |
| curator | fixed private context tool catalog + constant Curator developer instruction | bounded manifest/request/working state and appended private tool results; scope=Turn |
| finalize | **same as main** | appended finalization instruction; tool_choice=none; same session and cache key |

## Validation and limits

`tests/test_prompt_cache.py` verifies actual captured Responses JSON through an SDK mock transport, multi-Turn prefix extension and restart replay, same-schema finalization with tools disabled, branch rule refresh, immutable event anchors, opaque native ordering, complete-exchange overflow paging, header/history drift rejection, all request families, optional-key fallback and config aliases. Mock usage remains cached_tokens=0: these tests prove construction, not a real cache hit. Core/UI/permission/recovery and frontend regressions remain required.

Live validation uses temporary single-Git projects and the configured Right Code endpoint, with exact request-item hashes and actual model_calls usage. Avoid request/credential dumps. `cached_tokens>0` proves the service reported a hit; zero can still occur for a cold/expired/evicted entry, gateway behavior, eligibility thresholds or cache write timing. Do not add meaningless padding or repeat user tasks to manufacture a hit.

References: [OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching), [Responses create](https://developers.openai.com/api/reference/python/resources/responses/methods/create), [cache diagnostics](https://developers.openai.com/api/docs/guides/prompt-caching/diagnostics). Exact support and billing on Right Code are determined by its real responses.
