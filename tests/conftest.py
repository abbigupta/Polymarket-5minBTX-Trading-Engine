import pytest


@pytest.fixture(autouse=True)
def isolate_workspace_settings(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from gui import main_window

    monkeypatch.setattr(main_window, "QSettings", lambda *_args, **_kwargs: QSettings(
        str(tmp_path / "workspace.ini"), QSettings.Format.IniFormat,
    ))
