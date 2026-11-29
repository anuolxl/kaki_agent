# Lark document MCP (v0.6)

Kaki connects to the already installed `bytedcli mcp --allow-domains lark --load-mode lazy` stdio server. This is the existing CLI MCP bridge, not a new Open Platform app or an export of Codex credentials. It reuses the CLI's current user login. The official lark-openapi-mcp is another deployment choice requiring its own application credentials; it is not silently substituted here.

## Ownership and lifecycle

`Runtime → LarkMcp → StdioMcpClient → bytedcli MCP → lark docs`. Browser and Lark share one owner-task implementation per connection; each owner enters/exits its own MCP/anyio scopes. Browser retains its independent profile, aliases, output/artifact normalization and hard code-execution denials. No global MCP gateway tool is registered with the model. Only fixed document routes may cross `run_command`; `list_commands`, messaging, raw API, sharing, deleting and arbitrary command execution are not model capabilities.

TUI/headless eager initialization connects configured MCP backends. App opens history without networking and connects them before the first main task. Tools must be registered before assembling the first request so stable schemas do not grow mid-loop. A Lark connection failure emits a visible optional warning and keeps local coding tools usable. Runtime closes Lark, browser, provider and Store. SQLite remains schema3.

## Configuration and interfaces

`tools.mcpServers.lark` uses existing McpOptions: type=stdio, command=installed bytedcli, args=[--no-auto-upgrade,mcp,--allow-domains,lark,--load-mode,lazy], env={}, toolTimeout=180. Absent means disabled; unknown backend names still fail validation. `kaki-agent setup --lark` enables it after checking the two CLIs exist, `--no-lark` removes only Lark, omission preserves the current Lark setting. No login or secret copying is performed. Old provider/model/permissions/promptCache and camelCase/snake_case keys remain compatible; older strict versions require restoring the pre-upgrade config if they cannot read the new server name.

| Tool | Input | Effect |
|---|---|---|
| kaki_lark_prepare_document | audience, reader_task | session.write, local authoring draft only |
| kaki_lark_create_document | draft_id, content_file | external.write, explicit once approval |
| kaki_lark_read_document | doc, scope=full/outline | external.read; real revision returned |
| kaki_lark_write_document | doc, revision_id>=1, mode=append/replace_text; content_file or old_text/new_text | external.write, once approval, server revision guard |

Model-facing schemas are narrow host adapters. The actual cloud read/create/update uses MCP; local prepare/parse uses the embedded Lark CLI authoring workflow. Create requires a prepared draft before composing/copying XML. Only current-project artifact/workflow UTF-8 text up to512KiB is accepted. Text/table XML is allowlisted; resource tags, local uploads, scripts, doctypes, entities and credential patterns are rejected. Public hyperlinks are passive HTTP(S) links. File bytes/hash and draft metadata are bound in PreparedOperation and rechecked after approval. Append copies approved bytes to private content-addressed inputs outside model-writable workflow outputs.

## Private state and persistence

Workspace.state/lark contains drafts, authoring workspaces, frozen inputs and writes. Draft v1 requires draft_id,workspace_id,session_id,cwd,draft_path,decision,created; constructor is prepare_document, consumer is create_document. Session/project and destination containment are validated; old state without it needs a new draft. These paths are tool-owned state, not repository files or model input JSON callbacks.

Write receipt v1 contains state=pending/completed/failed/unknown,turn_id,session_id,fingerprint,action,created, and result when known. Create has one receipt per Turn; successful exact repetition returns the original URL and reused_receipt=true without RPC, changed arguments cannot create a second document in that Turn. An undetermined response/cancellation retains unknown and blocks blind replay; it does not claim distributed exactly-once. Updates use a per-fingerprint receipt and actual remote revision. Existing raw messages/tool_runs/events and ToolResult.executed/uncertain record the effect. No new SQLite fields or public authorization scopes are added.

MCP stdout/stderr and private receipts must not contain model keys. The CLI retains its own auth storage; do not read/downgrade its keychain or place access tokens in config, argv, screenshots or prompts. Connection/listing proves transport; actual document access is proven by an authorized read/write and readback.

## Literal replacement content (v0.6.1)

replace_text treats new_text as literal text: the host XML-escapes and wraps it in span before passing CLI --content. Thus @file, stdin sentinel -, XML resource markup and ampersands remain text, not host file inputs or resource uploads. The raw user arguments and the actual wrapped argv remain bound by the same operation fingerprint and review. No config or persisted schema fields change; append/create still use validated artifact files.
