"""Register (or refresh) the rigbridge MCP server in Claude Code's user config.

    python register_mcp.py            # add / update
    python register_mcp.py --remove   # take it back out

Edits ~/.claude.json in place with the json module rather than shelling out to
`claude mcp add`, because the CLI is not always on PATH. A .bak is written first.
"""

import argparse
import json
import os
import shutil
import sys

CONFIG = os.path.join(os.path.expanduser("~"), ".claude.json")
NAME = "rigbridge"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--remove", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(CONFIG):
        print("No Claude Code config at {}".format(CONFIG))
        return 1

    with open(CONFIG, "r", encoding="utf-8") as fh:
        config = json.load(fh)

    backup = CONFIG + ".bak"
    shutil.copyfile(CONFIG, backup)

    servers = config.setdefault("mcpServers", {})

    if args.remove:
        if servers.pop(NAME, None) is None:
            print("{} was not registered.".format(NAME))
            return 0
        print("Removed {}.".format(NAME))
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        servers[NAME] = {
            "type": "stdio",
            "command": sys.executable,
            "args": [os.path.join(here, "server", "rigbridge_mcp.py")],
            "env": {},
        }
        print("Registered {} -> {} {}".format(
            NAME, servers[NAME]["command"], servers[NAME]["args"][0]))

    with open(CONFIG, "w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2)

    print("Config updated (backup at {}).".format(backup))
    print("Restart Claude Code, then run /mcp to confirm.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
