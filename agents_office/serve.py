"""The viewer's static mount and its server-sent feature flags (shared by the hosted app and the local app).

``Features`` are decided by the server and sent to the page (``/api/features``): a flag that is off means the routes behind it are
not registered and the page never imports the module that draws it (``dj.js`` for ``dj``, ``cinematic.js`` for ``cinematic``). ``ChainStatic`` serves the static chain.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass

from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

from . import static as _static

DJ_FILES = ("dj.js", "vendor/hls-1.7.5.min.js", "vendor/hls.js-LICENSE.txt")   # served only while the ``dj`` flag is on
CINEMATIC_FILES = ("cinematic.js",) + tuple(f"vendor/{n}.js" for n in (   # served only while the ``cinematic`` flag is on
    "CopyShader", "EffectComposer", "FXAAShader", "LuminosityHighPassShader", "MaskPass", "OutputPass", "OutputShader",
    "Pass", "RenderPass", "ShaderPass", "UnrealBloomPass"))


@dataclass(frozen=True)
class Features:
    dj: bool = True
    cinematic: bool = False   # the GFX > Cinematic tier: off by default, no option shown, cinematic.js and its postprocessing files 404

    def hidden(self) -> frozenset:
        """Relative paths the static mount answers with a 404 because their flag is off."""
        return frozenset((() if self.dj else DJ_FILES) + (() if self.cinematic else CINEMATIC_FILES))

    def public(self) -> dict:
        return {"dj": self.dj, "cinematic": self.cinematic}


class ChainStatic:
    """ASGI app: the first chain directory holding the request's path serves it (``StaticFiles`` semantics, ``html=True``)."""

    def __init__(self, chain=None, hidden=frozenset()) -> None:
        self.chain = chain or _static.static_chain([_static.bundled_dir()])
        self.hidden = frozenset(hidden)
        self._apps = {d: StaticFiles(directory=d, html=True) for d in self.chain.dirs if d.is_dir()}

    def _pick(self, scope) -> StaticFiles | None:
        rel = scope.get("path", "")[len(scope.get("root_path", "")):].lstrip("/")
        root = self.chain.root_of(rel)
        return self._apps.get(root) if root is not None else None

    async def __call__(self, scope, receive, send) -> None:
        # normalise as StaticFiles does, so ``/./dj.js`` and ``//dj.js`` cannot slip past the hidden set
        rel = posixpath.normpath("/" + scope.get("path", "")[len(scope.get("root_path", "")):]).lstrip("/")
        if scope["type"] == "http" and rel in self.hidden:
            return await Response(status_code=404)(scope, receive, send)
        app = self._pick(scope) or next(reversed(self._apps.values()))   # a miss ends in the base directory's own 404
        await app(scope, receive, send)
