# Roles can run on agy, the Antigravity CLI

- A role can run on agy with any model it offers (Gemini's, and the Claude
  models it serves): choose **Antigravity (agy)** under **Runs on**, or
  `foreman role use <project> <role> --backend agy --model <id>`.
- Each run is held to the role's tools by agy's own permission rules, set by
  Foreman for that run; commands, edits and page fetches follow the role, and
  a browser, downloads and MCP servers are off.
- agy cannot be kept from web search or from a working copy's own hooks, so a
  sandboxed role, a role with no tools, and one without web search are refused
  on agy with the reason.
- `foreman worker check-agy` checks a machine's sign-in and lists its models.
  A spent agy usage window pauses the step until agy's reset time.
