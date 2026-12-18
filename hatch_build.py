"""Hatchling build hook that compiles the Meson project and packages the plugins."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import os
import shutil
import subprocess as sp
import sys

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from packaging import tags

__all__ = ('CustomHook',)

PLUGIN_SUFFIXES = ('.dll', '.dylib', '.so')
"""Shared-library suffixes copied into the wheel.

:meta hide-value:
"""


class CustomHook(BuildHookInterface[Any]):
    """Compile the plugins with Meson and stage them for the wheel."""

    source_dir = Path('build-wheel')
    """Meson build directory, kept separate from a developer's own ``build``."""
    target_dir = Path('vapoursynth') / 'plugins'
    """Directory the plugins are staged in, mirroring their location in ``site-packages``."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:  # ruff: ignore[unused-method-parameter]
        """
        Build the plugins and copy them next to the VapourSynth package.

        VapourSynth recursively autoloads every native plugin under
        ``<site-packages>/vapoursynth/plugins``, so installing the wheel is all
        that is needed to make ``scd`` and ``focus2`` available.

        Parameters
        ----------
        version : str
            Build target version. Unused.
        build_data : dict[str, Any]
            Build metadata consumed by the wheel builder.
        """
        build_data['pure_python'] = False
        # The plugins are loaded by VapourSynth itself rather than by CPython, so
        # they depend only on the operating system and architecture. Tag the
        # wheel accordingly instead of inferring an interpreter-specific tag,
        # which would require one wheel per Python version.
        universal2 = self._universal2()
        platform_tag = os.environ.get('SCENECHANGE_WHEEL_PLATFORM_TAG') or self._platform_tag(
            universal2=universal2
        )
        build_data['tag'] = f'py3-none-{platform_tag}'
        self.target_dir.mkdir(parents=True, exist_ok=True)
        plugins = self._build(self.source_dir)
        if not universal2:
            for path in plugins:
                shutil.copy2(path, self.target_dir)
            return
        # The SIMD backend is chosen per architecture at configure time, so each half of the
        # universal2 plugin comes from its own build and lipo joins them.
        cross_file = Path('tools') / 'macos-x86_64.ini'
        x86_64_plugins = {
            path.name: path
            for path in self._build(Path(f'{self.source_dir}-x86_64'), f'--cross-file={cross_file}')
        }
        for path in plugins:
            sp.run(
                (
                    '/usr/bin/lipo',
                    '-create',
                    str(path),
                    str(x86_64_plugins[path.name]),
                    '-output',
                    str(self.target_dir / path.name),
                ),
                check=True,
            )

    @staticmethod
    def _build(build_dir: Path, *extra_args: str) -> list[Path]:
        """
        Configure and compile the plugins in a Meson build directory.

        Parameters
        ----------
        build_dir : Path
            Meson build directory.
        *extra_args : str
            Additional ``meson setup`` arguments.

        Returns
        -------
        list[Path]
            The compiled plugin libraries.
        """
        meson = (sys.executable, '-m', 'mesonbuild.mesonmain')
        setup = [
            *meson,
            'setup',
            str(build_dir),
            # Wheels link the release CRT. Meson configures a debug build
            # type by default. The default selects /MDd through
            # b_vscrt=from_buildtype, and the resulting DLLs require debug
            # runtimes most users do not have installed.
            '--buildtype=release',
            '-Db_vscrt=md',
            '-Dtests=disabled',
            *extra_args,
        ]
        if (build_dir / 'meson-info').is_dir():
            # ``--vsenv`` is read-only after the first configure, so it may only
            # be passed when the build directory is created.
            setup.append('--reconfigure')
        else:
            # Activate the Visual Studio environment on Windows, where MSVC is
            # required. Ignored elsewhere.
            setup.append('--vsenv')
        sp.run(setup, check=True)
        sp.run([*meson, 'compile', '-C', str(build_dir)], check=True)
        return [
            path
            for path in (build_dir / 'native').glob('*')
            if path.is_file() and path.suffix in PLUGIN_SUFFIXES
        ]

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:  # ruff: ignore[unused-method-parameter]
        """
        Remove the staged plugin tree once the wheel has been written.

        Parameters
        ----------
        version : str
            Build target version. Unused.
        build_data : dict[str, Any]
            Build metadata. Unused.
        artifact_path : str
            Path of the built wheel. Unused.
        """
        shutil.rmtree(self.target_dir.parent, ignore_errors=True)

    @staticmethod
    def _universal2() -> bool:
        """
        Report whether the build targets both macOS architectures.

        cibuildwheel requests a universal2 build by listing both architectures in ``ARCHFLAGS``.

        Returns
        -------
        bool
            ``True`` when building on macOS for arm64 and x86_64 together.
        """
        archs = os.environ.get('ARCHFLAGS', '').split()[1::2]
        return sys.platform == 'darwin' and {'arm64', 'x86_64'} <= set(archs)

    @staticmethod
    def _platform_tag(*, universal2: bool = False) -> str:
        """
        Work out the platform tag the wheel should carry.

        On macOS :py:func:`packaging.tags.platform_tags` reports the version of
        the machine doing the build, which would tag the wheel as requiring
        whatever the runner happens to run and hide it from everyone on an
        older release. Honour ``MACOSX_DEPLOYMENT_TARGET``, which is what the
        plugins are actually built against, when it is set.

        Parameters
        ----------
        universal2 : bool
            Tag the wheel for both macOS architectures.

        Returns
        -------
        str
            Platform tag, for example ``macosx_11_0_arm64``.
        """
        arch = 'universal2' if universal2 else None
        if sys.platform == 'darwin' and (target := os.environ.get('MACOSX_DEPLOYMENT_TARGET')):
            major, _, minor = target.partition('.')
            return next(iter(tags.mac_platforms(version=(int(major), int(minor or 0)), arch=arch)))
        if arch:
            return next(iter(tags.mac_platforms(arch=arch)))
        return next(tags.platform_tags())
