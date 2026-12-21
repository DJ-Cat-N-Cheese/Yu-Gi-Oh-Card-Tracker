import importlib
import sys


_MISSING = object()


def _set_module(name, module):
    """Put ``module`` (or nothing) at ``name``, also as attribute of its package:
    ``from package import name`` reads the attribute."""
    parent, _, child = name.rpartition(".")
    package = sys.modules.get(parent)
    if module is _MISSING:
        current = sys.modules.pop(name, _MISSING)
        if package is not None and getattr(package, child, _MISSING) is current:
            delattr(package, child)
    else:
        sys.modules[name] = module
        if package is not None:
            setattr(package, child, module)


def import_with_module_mocks(module_name, module_mocks, purge=()):
    """Import a module with temporary sys.modules fakes and leave no global mocks behind."""
    purge_names = (module_name, *purge)
    purged_originals = {name: sys.modules.get(name, _MISSING) for name in purge_names}
    mock_originals = {name: sys.modules.get(name, _MISSING) for name in module_mocks}

    for name in purge_names:
        _set_module(name, _MISSING)
    loaded_before = set(sys.modules) | set(module_mocks)

    try:
        sys.modules.update(module_mocks)
        module = importlib.import_module(module_name)
    finally:
        for name, original in mock_originals.items():
            if original is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    # App modules first imported here hold the fakes: other tests must import them afresh.
    for name in [n for n in sys.modules if n.startswith("src.") and n not in loaded_before]:
        _set_module(name, _MISSING)
    for name, original in purged_originals.items():
        _set_module(name, original)
    return module
