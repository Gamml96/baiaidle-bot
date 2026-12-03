"""
Isolamento de configuração para a suíte de testes.

Sem isto, os testes escrevem em `config_user.json` (o arquivo de configuração
REAL do bot em uso). Além de corromper a configuração do usuário, isso cria
dependência oculta de ordem entre testes: um teste que ativa uma task do Codex
ou do Passe altera o comportamento de testes em outros arquivos.

Este fixture redireciona SETTINGS_FILE para um arquivo temporário por teste e
limpa o cache de settings, garantindo que cada teste comece dos DEFAULT_SETTINGS.
"""

import pytest

from baiaidle import settings as settings_module


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Redireciona config_user.json para um arquivo temporário e limpa o cache."""
    monkeypatch.setattr(settings_module, "SETTINGS_FILE", tmp_path / "config_user.json")
    monkeypatch.setattr(settings_module, "_cached_settings", None)
    yield
    monkeypatch.setattr(settings_module, "_cached_settings", None)
