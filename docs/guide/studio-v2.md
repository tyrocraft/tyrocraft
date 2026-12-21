# Workflow Studio v2 (preview)

Studio v2 is a redesigned copy of the [Workflow Studio](studio.md) UI, served by the same server at `/v2/` (such as http://127.0.0.1:8765/v2/) so both can be compared; it uses the same API, store and settings, and only how pages look and flow differs.

It lives in `agent_framework/studio/static/v2/`, a full copy of `static/`: v1 is unchanged, and either version can be removed by deleting its files. Its API calls go to `../api/`. The name, theme, draft and other browser preferences are shared with v1 (same `localStorage` keys). The **v1** link at the right of the header goes back to the current Studio.

What v2 changes, page by page (everything not listed works as in [Workflow Studio](studio.md)):

- **App bar**: Runs, Workflows, Inbox (with its count), Analytics and Schedules; Schemas and Settings under **More** (closes on Escape or a click elsewhere). **New workflow** opens the Create page. Your name shows as initials and links to Settings (*Set your name* until it is set).
- **Runs** (`#/`):
  - The last 24 hours as tiles, dry runs left out: runs started, success rate (succeeded of those that succeeded or failed), runs waiting for a person (any age; links to the Inbox), and the p95 duration of finished runs.
  - Status chips with counts: *All*, *Running* (queued and running), *Waiting* (suspended), *Failed* (failed and abandoned), *Succeeded* and, when there are any, *Cancelled*. They filter the listed runs in the browser (`#/?status=failed`), so each chip counts the runs it would show. **Hide dry runs** (`hide_dry=1`) leaves dry runs out of the chips and the table; the workflow filter (`workflow_id=`) still asks the server.
  - The table: status first; the workflow with its version, how the run started (*manual*, *scheduled*, *dry run* or *dry run · draft*, from its tags) and its error; when it started, in words (*5 min ago*; hover for the time); its duration with a bar relative to the longest listed run; nodes executed and failed.

Its helpers without the DOM (`static/v2/lib.js`) are tested in Node, as `graph.js` is.
