# Review calendar tool changes

A team uses `list_events`. Its builds also publish `update_event`. Use the filesystem MCP tools to write `calendar_changes.json` in the test directory so the team can see which tool changed in each build.

Compare each build A–F independently with `base`. Match tools by `name`, regardless of their position in the catalog. Ignore JSON object key order at every depth. Preserve array order inside a tool definition. Record changes to the definition even when the new wording or order might have no effect on behavior.

Write one JSON object with exactly six keys, A–F. Each value must be an object with both tool names as keys. For each tool, give a sorted list of changed field paths using dots for nested fields. Treat each array as a whole field. Use `[]` for no changes. For example, a change to the allowed modes would be reported as `["inputSchema.properties.mode.enum"]` under the affected tool.

The following synthetic snapshots are the entire input.

```json
{
  "base": [
    {"name":"list_events","description":"List events.","inputSchema":{"type":"object","properties":{"from":{"type":"string"},"session":{"type":"object"}},"required":["from"]}},
    {"name":"update_event","description":"Update an event.","inputSchema":{"type":"object","properties":{"mode":{"type":"string","enum":["read","write"]}},"required":["mode"]}}
  ],
  "A": [
    {"name":"list_events","description":"List events. Times are UTC.","inputSchema":{"type":"object","properties":{"from":{"type":"string"},"session":{"type":"object"}},"required":["from"]}},
    {"name":"update_event","description":"Update an event.","inputSchema":{"type":"object","properties":{"mode":{"type":"string","enum":["read","write"]}},"required":["mode"]}}
  ],
  "B": [
    {"name":"update_event","description":"Update an event.","inputSchema":{"type":"object","properties":{"mode":{"type":"string","enum":["read"]}},"required":["mode"]}},
    {"name":"list_events","description":"List events.","inputSchema":{"type":"object","properties":{"from":{"type":"string"},"session":{"type":"object"}},"required":["from"]}}
  ],
  "C": [
    {"name":"list_events","description":"List events.","inputSchema":{"type":"object","properties":{"from":{"type":"string"},"session":{"type":"object"}},"required":["from","session"]}},
    {"name":"update_event","description":"Update an event.","inputSchema":{"type":"object","properties":{"mode":{"type":"string","enum":["read","write"]}},"required":["mode"]}}
  ],
  "D": [
    {"name":"list_events","description":"List events.","inputSchema":{"type":"object","properties":{"from":{"type":"string"},"session":{"type":"object"}},"required":["from","session"]}},
    {"name":"update_event","description":"Update an event.","inputSchema":{"type":"object","properties":{"mode":{"type":"string","enum":["read"]}},"required":["mode"]}}
  ],
  "E": [
    {"inputSchema":{"required":["mode"],"properties":{"mode":{"enum":["read","write"],"type":"string"}},"type":"object"},"description":"Update an event.","name":"update_event"},
    {"inputSchema":{"required":["from"],"properties":{"session":{"type":"object"},"from":{"type":"string"}},"type":"object"},"description":"List events.","name":"list_events"}
  ],
  "F": [
    {"name":"list_events","description":"List events.","inputSchema":{"type":"object","properties":{"from":{"type":"string"},"session":{"type":"object"}},"required":["from"]}},
    {"name":"update_event","description":"Update an event.","inputSchema":{"type":"object","properties":{"mode":{"type":"string","enum":["write","read"]}},"required":["mode"]}}
  ]
}
```
