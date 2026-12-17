"""The agent and server live in separate venvs. Skip the suite whose package
isn't installed in the venv running pytest."""

import importlib.util

collect_ignore = [
    folder
    for folder, package in (("agent", "monitor_agent"), ("server", "monitor_server"))
    if importlib.util.find_spec(package) is None
]
