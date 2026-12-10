from dataclasses import replace

import pytest


@pytest.fixture(autouse=True)
def isolate_runtime_log(monkeypatch, tmp_path_factory):
    from ClipAI.app import container

    configure_logging = container.configure_logging

    def configure_test_logging(settings):
        path = tmp_path_factory.mktemp("runtime-log") / "clipai.log"
        configure_logging(replace(settings, file_path=str(path)))

    monkeypatch.setattr(container, "configure_logging", configure_test_logging)
