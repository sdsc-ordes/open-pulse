---
title: MCP Endpoint
slug: /reference/mcp
---

# MCP Endpoint

The Hub exposes a [Model Context Protocol](https://modelcontextprotocol.io)
server at **`/mcp`**, so an AI agent can connect to an OpenPulse instance and
query its knowledge stores directly — for example
`https://openpulse.epfl.ch/mcp`.

- **Transport:** Streamable HTTP, stateless, JSON responses. One `POST` per
  request; there is no session to keep alive.
- **Auth:** a Hub credential sent as `Authorization: Bearer <token>`. HTTP
  Basic also works, with the credential as the password.

## Getting a token

Create a reader token on the Hub's **Users** page (admin only) and give it to
the agent. A reader token can be limited to specific named graphs, and can be
revoked at any time. The shared reader password (`HUB_AUTH_READER`) and the
admin password (`HUB_AUTH`) are accepted too, but a per-agent reader token is
the right choice: it is attributable, scoped and revocable.

## Connecting

Claude Code:

```bash
claude mcp add --transport http openpulse https://openpulse.epfl.ch/mcp \
  --header "Authorization: Bearer $OPENPULSE_TOKEN"
```

Any client that reads an MCP server configuration file:

```json
{
  "mcpServers": {
    "openpulse": {
      "type": "http",
      "url": "https://openpulse.epfl.ch/mcp",
      "headers": { "Authorization": "Bearer <token>" }
    }
  }
}
```

A raw request, to check connectivity:

```bash
curl -s https://openpulse.epfl.ch/mcp \
  -H "Authorization: Bearer $OPENPULSE_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Clients that only support OAuth sign-in for remote servers cannot connect
yet: the endpoint accepts a static token, not an OAuth flow.

## Tools

These are the same tools the Hub's built-in agent chat uses.

| Tool | What it does |
| --- | --- |
| `run_sparql` | Read query (`SELECT` / `ASK` / `DESCRIBE` / `CONSTRUCT`) on the RDF store: the repository metadata and the crawl graph (`<urn:pulse:graph:crawl>`: accounts, repositories, and who contributes to, owns, forks or depends on what). |
| `run_opensearch` | Search the GrimoireLab activity indices. |
| `run_duckdb` | SQL over the tabular source indexes, in a read-only sandbox. |
| `gme_search` | Semantic search across the indexed sources. |
| `chaoss_metrics` | List the CHAOSS metric catalogue, or compute one metric for a repository. |
| `extract_metadata`, `run_crawler` | Launch jobs. **Admin only**, and never on a read-only Hub. |

## Access rules

The endpoint applies the same rules as the rest of the Hub
([Access Control](./access-control.md)):

- A reader sees and can call only the read tools. The job-launching tools are
  neither listed nor executable for a reader.
- A reader token's named-graph scope limits what `run_sparql` can read.
- Ten failed sign-in attempts within five minutes from one client return
  `429` with a `Retry-After` header.
- A revoked token stops working immediately.
