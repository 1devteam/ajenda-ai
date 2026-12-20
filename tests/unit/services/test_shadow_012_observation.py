"""Shadow 012 diagnostic boundary tests."""
import sys

import pytest

from backend.services.shadow_observation import observe
from backend.services.shadow_observation.observer import digest


def test_requires_explicit_synthetic_scope(tmp_path):
    with pytest.raises(ValueError):
        with observe(tmp_path / "trace"):
            pass
    assert not (tmp_path / "trace").exists()


@pytest.mark.skipif(sys.version_info[:2] == (3, 12), reason="Unsupported version guard")
def test_unsupported_python(tmp_path):
    with pytest.raises(RuntimeError, match="Python 3.12"):
        with observe(tmp_path / "trace", synthetic_only=True):
            pass


@pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="Frozen observer qualification scope")
def test_observation(tmp_path):
    with observe(tmp_path / "trace", synthetic_only=True) as observer:
        assert digest({"value": 3})
    assert observer.calls == observer.completed > 0
    assert sys.gettrace() is None


@pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="Frozen observer qualification scope")
def test_exception_restores_trace(tmp_path):
    with pytest.raises(ValueError, match="example"):
        with observe(tmp_path / "trace", synthetic_only=True):
            raise ValueError("example")
    assert sys.gettrace() is None
