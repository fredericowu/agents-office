"""Entry point of the plugin's launchers (hooks/emit and hooks/office): run the bundled copy of the package, never an installed one.

    python entry.py emit <HookEvent>      the hook emitter (always exits 0, prints at most the SessionStart message)
    python entry.py office <subcommand>   the plugin command behind /agents-office:office

This folder goes first on ``sys.path`` (a script's own folder is ``sys.path[0]``) and on ``PYTHONPATH``, so the detached children the
emitter starts import the same copy. Standard library only; runs on Python 3.9 or newer. Native Windows is not supported (WSL is): there the entry says so instead of failing silently.
"""
import os
import sys

LIB = os.path.dirname(os.path.abspath(__file__))


NO_WINDOWS = "agents-office does not run on native Windows (it needs POSIX fork and file locks), so it sends nothing. Use WSL."


def _windows(which, rest):
    if which == "office":
        print(NO_WINDOWS, file=sys.stderr)
        return 1
    if rest[:1] == ["SessionStart"]:   # one line a day, like the no-Python message
        try:
            home = os.environ.get("AGENTS_OFFICE_HOME") or os.path.join(os.path.expanduser("~"), ".agents-office")
            mark = os.path.join(home, "run", "windows")
            import time
            if not os.path.exists(mark) or time.time() - os.path.getmtime(mark) > 86400:
                os.makedirs(os.path.dirname(mark), exist_ok=True)
                open(mark, "w").close()
                print('{"systemMessage": "agents-office: ' + NO_WINDOWS + '"}')
        except OSError:
            pass
    return 0


def main(argv):
    sys.path[:] = [LIB] + [p for p in sys.path if p and os.path.abspath(p) != LIB]
    rest = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and os.path.abspath(p) != LIB]
    os.environ["PYTHONPATH"] = os.pathsep.join([LIB] + rest)
    which = argv[0] if argv else ""
    if os.name == "nt":   # the emitter forks and locks files with POSIX calls: say so instead of failing silently
        return _windows(which, argv[1:])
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
