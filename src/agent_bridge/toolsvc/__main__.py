"""`python -I -m agent_bridge.toolsvc`: the `abc-tools` MCP server over stdio (see `server.py`)."""

from agent_bridge.toolsvc.server import main

if __name__ == "__main__":
    main()
