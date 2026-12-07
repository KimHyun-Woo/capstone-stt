"""Capstone STT web service."""

import sys

if sys.platform == "win32" and sys.prefix != sys.base_prefix:
    from importlib.machinery import ExtensionFileLoader, PathFinder
    from os.path import abspath, normcase

    _venv_prefix = normcase(abspath(sys.prefix)).rstrip("\\") + "\\"

    class _WindowsPathFinder(PathFinder):
        @classmethod
        def find_spec(cls, fullname, path=None, target=None):
            spec = super().find_spec(fullname, path, target)
            if spec is None or not isinstance(spec.loader, ExtensionFileLoader):
                return spec
            filename = spec.loader.path
            if filename.startswith(("\\\\?\\", "\\\\.\\")):
                return spec
            filename = abspath(filename)
            if not normcase(filename).startswith(_venv_prefix):
                return spec

            # Use extended syntax for DLLs and their native imports from this virtualenv.
            if filename.startswith("\\\\"):
                filename = "\\\\?\\UNC\\" + filename[2:]
            else:
                filename = "\\\\?\\" + filename
            spec.origin = filename
            spec.loader = ExtensionFileLoader(fullname, filename)
            return spec

    if PathFinder in sys.meta_path:
        sys.meta_path[sys.meta_path.index(PathFinder)] = _WindowsPathFinder
