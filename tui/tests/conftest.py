import os
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
os.environ["AI_QUOTA_LANG"] = "zh-Hans"
os.environ["AI_QUOTA_BUILTIN_LOCALES"] = str(ROOT / "locales")


@pytest.fixture
def locale_fixtures():
    return next(path for name in ("ai-quota-hud", "hud")
                if ((path := ROOT / name / "Tests/fixtures/locales") / "cases.json").is_file())


@pytest.fixture
def english(tmp_path, monkeypatch):
    import ai_quota_tui as tui

    monkeypatch.setenv("AI_QUOTA_LANG", "en")
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
