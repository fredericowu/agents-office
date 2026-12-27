"""Entry point of the plugin's launchers (hooks/emit and hooks/office): run the bundled copy of the package, never an installed one.

    python entry.py emit <HookEvent>      the hook emitter (always exits 0, prints at most the SessionStart message)
    python entry.py office <subcommand>   the plugin command behind /agents-office:office

This folder goes first on ``sys.path`` (a script's own folder is ``sys.path[0]``) and on ``PYTHONPATH``, so the detached children the
emitter starts import the same copy. Standard library only; runs on Python 3.9 or newer.
"""
import os
import sys

LIB = os.path.dirname(os.path.abspath(__file__))


def main(argv):
    sys.path[:] = [LIB] + [p for p in sys.path if p and os.path.abspath(p) != LIB]
    rest = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and os.path.abspath(p) != LIB]
    os.environ["PYTHONPATH"] = os.pathsep.join([LIB] + rest)
    which = argv[0] if argv else ""
    if which == "emit":
        try:
            from agents_office import emitter
            return emitter.main(argv[1:])
        except BaseException:  # noqa: BLE001 - a hook never fails the session and never prints
            return 0
    if which == "office":
        from agents_office import plugin
        return plugin.main(argv[1:])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
