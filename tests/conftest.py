"""
Isolamento de configuração para a suíte de testes.

Sem isto, os testes escrevem em `config_user.json` e `autoboss_preset.json`
(arquivos de configuração REAIS do bot em uso), corrompendo a configuração do
usuário e criando dependência oculta de ordem entre testes.

Este fixture redireciona SETTINGS_FILE e PRESET_FILE para arquivos temporários
por teste e limpa os caches, garantindo que cada teste comece do estado padrão.
"""

import pytest

from baiaidle import settings as settings_module
from baiaidle import autoboss_scheduler


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Redireciona config_user.json e autoboss_preset.json para arquivos temporários."""
    monkeypatch.setattr(settings_module, "SETTINGS_FILE", tmp_path / "config_user.json")
    monkeypatch.setattr(settings_module, "_cached_settings", None)
    monkeypatch.setattr(autoboss_scheduler, "PRESET_FILE", tmp_path / "autoboss_preset.json")
    yield
    monkeypatch.setattr(settings_module, "_cached_settings", None)
