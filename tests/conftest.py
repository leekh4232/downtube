import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))


@pytest.fixture(autouse=True)
def isolated_error_file(tmp_path, monkeypatch):
    """업데이트 실패 기록 파일이 사용자의 실제 앱 데이터 폴더에 닿지 않게 함"""
    import updater
    monkeypatch.setattr(updater, "ERROR_FILE", str(tmp_path / "conf" / "update-error.txt"))
