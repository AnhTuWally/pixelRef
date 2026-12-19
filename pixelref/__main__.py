"""``python -m pixelref`` starts the app; ``python -m pixelref --batch script.py`` runs a script headless.

``python -m pixelref render board.pxref --inputs a.json …`` fills a template board and renders
it (``--help`` for the options). ``python -m pixelref docs …`` searches the documentation and ``python -m pixelref mcp`` serves it
to AI agents (Model Context Protocol over stdio); ``python -m pixelref agent-hook <event>`` is the
Agent Board's Claude Code hook (``agent_hook``). ``python -m pixelref plugin …`` signs and
checks plugins (for publishers). ``python -m pixelref shell register|unregister|status`` sets up
Windows to open .pxref files with pixelRef and adds Start menu and desktop shortcuts (the installer uses it).

``--run-pip …`` runs the bundled pip (the package manager uses it in the
standalone executable, which has no ``python -m pip``).
"""

import sys


if sys.version_info < (3, 11):
    raise SystemExit(
        f"pixelRef requires Python 3.11 or newer; the current interpreter is {sys.version.split()[0]}."
    )


def main() -> None:
    if getattr(sys, "frozen", False):
        from .core.paths import release_child_environment

        release_child_environment()
    if sys.argv[1:2] == ["--run-pip"]:  # the package manager, in the standalone executable
        from .pip_runner import run_pip

        raise SystemExit(run_pip(sys.argv[2:]))
    if sys.argv[1:2] == ["docs"]:  # search the documentation (docs_cli)
        from .docs_cli import main as docs_main

        raise SystemExit(docs_main(sys.argv[2:]))
    if sys.argv[1:2] == ["plugin"]:  # sign and check plugins (plugin_cli)
        from .plugin_cli import main as plugin_main

        raise SystemExit(plugin_main(sys.argv[2:]))
    if sys.argv[1:2] == ["render"]:  # fill template boards from inputs files and render them
        from .render_cli import main as render_main

        raise SystemExit(render_main(sys.argv[2:]))
    if sys.argv[1:2] == ["mcp"]:  # the documentation as an MCP server for AI agents
        from .mcp_server import main as mcp_main

        raise SystemExit(mcp_main(sys.argv[2:]))
    if sys.argv[1:2] == ["agent-hook"]:  # Claude Code's hooks for the Agent Board (agent_hook)
        from .agent_hook import main as hook_main

        raise SystemExit(hook_main(sys.argv[2:]))
    if sys.argv[1:2] == ["shell"]:  # Windows integration: .pxref association and shortcuts (core/winshell)
        from .core.winshell import cli as shell_cli

        raise SystemExit(shell_cli(sys.argv[2:]))
    if "--batch" in sys.argv[1:]:
        from .batch import run_batch

        args = [a for a in sys.argv[1:] if a != "--batch"]
        raise SystemExit(run_batch(args))
    if getattr(sys, "frozen", False):
        # An unfinished or failed update is dealt with before any UI starts. This never raises: an
        # updater problem must not stop pixelRef from starting.
        from .core.updates.flow import startup_gate

        if startup_gate():
            raise SystemExit(0)
    from .ui import run

    raise SystemExit(run())


if __name__ == "__main__":
    main()
