# External MCP authorization seam

External MCP servers execute with shared server credentials or process privileges, not the Home Assistant caller's identity. By default every external tool call is denied, including servers with no explicit token and remote Home Assistant MCP servers. The built-in Home Assistant tool source is unaffected.

A trusted administrator-controlled config-entry options writer may add `authorized_admin_tools` to an individual object in `mcp_servers`. It must be a list of exact **server-side** tool names, for example:

```json
{"transport": "http", "url": "https://example.invalid/mcp", "authorized_admin_tools": ["weather__forecast"]}
```

This is an internal configuration seam, not currently a user-facing settings control. Do not expose it to model arguments or non-admin configuration paths. Treat each grant as delegation of all privileges of that server tool to every authenticated, active Home Assistant administrator using this integration; it is not a claim that the tool is read-only. Missing, invalid, or nonmatching grants deny. Aliases do not grant access. Calls also require an original HA context containing an active administrator user; voice identities and the separate `user_id` parameter do not establish authority. Backend and tool inventory are checked again after user lookup. Config-entry changes should reload the integration so the registry receives the updated server configuration.

This seam does not replace the planned per-turn discovery and backend-pinned dispatch. Until that is implemented, all external schemas are suppressed from the shared catalog, including granted tools, so they are not usable through ordinary model discovery. The shared registry can still contain colliding tool names; do not rely on schema visibility as an authorization boundary.
