# MCP

The MCP server gives the Troubleshoot assistant read-only tools. A tool sees
only what the caller sees in the dashboard.

## Files

- `__init__.py`: the `dashboard_mcp` server and its `handler` endpoint. The
  handler refuses a team without `troubleshoot_enabled`, and keeps staff in the
  context of the team that they picked.
- `dashboard.py`: the general tools `list_doctypes`, `list_documents` and
  `get_document`. They call `press.api.client`.
- `doctypes.py`: one line about each document type that the tools can read,
  which `list_doctypes` returns. Add a line when you add a doctype to
  `ALLOWED_DOCTYPES`: a test fails without it.
- `whitelist.py`: the `@mcp_whitelist` decorator. Put it on a read-only
  `press.api` function or doctype method to make it a tool.
- `whitelisted_tools.py`: makes the tools from the functions that have
  `@mcp_whitelist`.
- `runner.py`: runs the tools in this process for the Troubleshoot reply loop.
  A tool error goes back to the model as text.
- `support_ticket.py`: `get_support_ticket_form` reads Helpdesk's new ticket
  form as this team sees it, and `draft_support_ticket` drafts a ticket from
  it. `draft_ticket_reply` drafts a reply that adds what Troubleshoot found to
  one of the user's tickets that isn't closed. The draft tools are the only
  ones not marked read-only, but they save nothing: the user edits each draft
  and sends it from the chat page. A reply goes on the ticket's thread as a
  customer reply from the Helpdesk service account, naming the user.
- `past_tickets.py`: `list_my_support_tickets` lists the user's own past
  tickets. It takes no arguments: the code picks the signed-in user.
  `read_my_support_ticket` reads one ticket's emails, and Helpdesk only finds
  it when the signed-in user raised it. Agents' internal notes (HD Ticket
  Comment) are never read.
- `plans.py`: `list_site_plans` and `list_server_plans` list the plans the
  user can pick, with the dashboard's plan pickers' rules, so the model
  recommends only plans the user can take. Site plans are for one site (its
  server kind, provider and bench), and server plans for one server or region.
  Both need the team to own the site or server.
- `bench_code.py`: `read_bench_code` reads the app code a bench runs, with
  one of cat, head, tail, ls, wc, stat, grep or find. It checks the team and
  Press Roles; the Agent's `/benches/<bench>/code/read` checks the tool, its
  options and its paths, and runs it without a shell in the bench's container.
- `bench_storage.py`: `get_bench_storage_breakdown` cuts the bench's branch out
  of the Agent's storage breakdown of its server, which covers every bench
  there, so it works only on a server the team owns. The Agent keeps the 5
  largest entries a level, so a small bench can be missing. A server is
  scanned at most once in 2 minutes, and a failed scan isn't cached.
  Prometheus can't replace it: node_exporter measures whole filesystems, not
  folders.
- `shared_server.py`: `shared_server_analytics` reads one Prometheus metric of
  the shared application or database server that a site runs on, with the
  server's name. It needs access to the site, not the server, so it offers only
  whole-server totals: never the per-site breakdowns, which name other teams'
  sites. For a site on the team's own server it refuses and points to
  `server_analytics`.
- The tools that read through the Agent (bench code and storage, logs,
  processes, running queries) are `BENCH_TOOLS` in the conversation's
  controller. Each call must name a site or bench that the chat's Bench Access
  covers.
- `site_database.py`: `run_read_only_query` runs one read-only SQL query on a
  site, through the Agent's read-only mode. It works only on a site that the
  chat's Site Database Access covers, whatever the plan, as SQL Playground
  does: the plan's Database Access is for database users. Each query goes into
  SQL Playground Log.
- Both kinds of access come from the switches of the picked site, bench group
  or server, and from rows the user allows later (`access.py`). Access to a
  bench group or server covers its sites and benches. For anything else the
  model calls `request_access` (`access_request.py`), which pauses the answer
  until the user decides, or for 2 minutes.
- The tools and the system prompt stay the same all chat long, so the
  provider's prompt cache holds when access changes. The model gets every
  tool, and the system prompt lists each tool that needs access, with the
  first paragraph of its description. The access the chat has now goes in a
  note after the chat, as the time does. A call outside the access is refused,
  and the error tells the model to call `request_access`.
- Each question goes to the model with `[Sent <time> UTC]` before it, from
  when its message was saved. It's added for the request only, never saved or
  shown. UTC keeps it the same when the user's time zone changes, so the
  cached chat holds.
- `browser_fetch.py`: fetches the tools leave to the user's browser, so GitHub
  counts them against the user. A tool that needs one pauses the answer until the
  browser sends it. `server_fetch.py` fetches instead when the chat page has left.
- `github_code.py`: `read_github_code` and `find_github_files` read public
  GitHub code through the user's browser. Troubleshoot's chat only.
- `troubleshoot_kb.py`: `search_troubleshoot_kb`, `read_troubleshoot_kb` and
  `read_troubleshoot_issue` search and read the support knowledge base (a public
  GitHub repository of issues by product, one page each, built from support
  tickets), through the user's browser. The search scores the issues in its
  `index.json` by tags and title, and puts the most recently seen first among
  equal matches. Each result says how many tickets reported the issue and when
  the first and last were opened. Troubleshoot's chat only.
- `frappe_docs.py`: `search_frappe_docs` and `read_frappe_docs` search and
  read docs.frappe.io. Press fetches them, because docs.frappe.io doesn't allow
  calls from other sites' pages.
- `frappe_forum.py`: `search_frappe_forum` and `read_frappe_forum_topic` search and
  read the community forum at discuss.frappe.io. A last resort, at most 2
  searches an answer, because forum posts are often old.
- `guardrails/redaction.py`: removes secrets from every result.
- `tools/telemetry/clients.py`: the Prometheus and Elasticsearch clients. The
  support agent and Request Abuse Daily use them. They are not tools.

The draft tools aside, every tool is marked `readOnlyHint`, because MCP clients
treat a tool without annotations as one that may write.

## Removed staff tools

The first MCP server ([#6539](https://github.com/frappe/press/pull/6539)) had 66
tools for System Managers: documents, routes, codebase, telemetry and server
actions. They read the database directly, with no team scope. They were removed
because the dashboard tools replace them.

The last commit that has them is `5be72fd4aa07ec1a4e8f88b91a4f905fa92ff635` on
`develop`. To see them again:

```bash
git checkout 5be72fd4aa07ec1a4e8f88b91a4f905fa92ff635 -- press/mcp/tools press/mcp/utils.py
```

Before you serve them again, put them behind the dashboard's checks.
