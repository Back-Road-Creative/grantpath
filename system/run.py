"""Start GrantPath on http://127.0.0.1:5001 (localhost only).

Set GRANTPATH_DEBUG=1 to enable Flask's auto-reloader while developing. It is
off by default, and the interactive Werkzeug debugger stays off either way --
that console executes arbitrary code for anyone who can reach the port.
"""

import os

from app import create_app

if __name__ == "__main__":
    debug = os.environ.get("GRANTPATH_DEBUG") == "1"
    create_app().run(
        host="127.0.0.1",
        port=5001,
        debug=debug,
        use_reloader=debug,
        use_debugger=False,
    )
