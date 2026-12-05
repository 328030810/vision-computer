# Vision Computer examples

All examples use the real engines. They need an interactive desktop session;
headless/session-0 environments return real capture/input errors.

| File | What it shows | Run |
|---|---|---|
| `basic_screenshot.py` | Capture once and save a PNG with metadata | `python examples/basic_screenshot.py --out screen.png` |
| `find_and_click.py` | Wait for a template, locate it and click its center | `python examples/find_and_click.py templates/login_button.png` |
| `macro_example.json` | A 5-step macro using image steps and typing | `vision-computer macro examples/macro_example.json --dry-run --countdown 0` |
| `rule_example.json` | A 3-rule reactive loop with idle and stop conditions | `vision-computer rule examples/rule_example.json --dry-run --countdown 0` |
| `plugin_example/` | A complete plugin with two tools and a manifest | see `plugin_example/README.md` |
| `anthropic_agent.py` | Claude computer-use agent example | `python examples/anthropic_agent.py` |
| `openai_agent.py` | OpenAI function-calling agent example | `python examples/openai_agent.py` |
| `gemini_agent.py` | Gemini function-calling agent example | `python examples/gemini_agent.py` |
| `mcp_client.py` | MCP client example | `python examples/mcp_client.py` |

The macro and rule JSON files refer to template images (`email_field.png`,
`submit_button.png`, `cookie_accept.png`, ...) that you must capture from your
own UI. Put them next to the JSON file or in `templates/` and adjust the
`image` fields.

Never record passwords into a macro: typed text is stored in plaintext.
