"""
Isolamento de configuração para a suíte de testes.

Sem isto, os testes escrevem em `config_user.json` e `autoboss_preset.json`
(arquivos de configuração REAIS do bot em uso), corrompendo a configuração do
usuário e criando dependência oculta de ordem entre testes.

Este fixture redireciona SETTINGS_FILE e PRESET_FILE para arquivos temporários
por teste e limpa os caches, garantindo que cada teste comece do estado padrão.

Também redireciona `hunts_cache.json` para um arquivo temporário com um cache
de exemplo: o arquivo real é gerado pelo bot em uso e está no .gitignore, então
sem isto os testes que resolvem nome/level de hunt só passam na máquina do
usuário e falham num clone limpo/CI.
"""

import json

import pytest

from baiaidle import settings as settings_module
from baiaidle import autoboss_scheduler
from baiaidle import hunts as hunts_module

# Hunts reais usadas pelos testes (nome/level conferem com o jogo); o restante
# é preenchimento para o cache de exemplo ter tamanho realista (>= 80).
_SAMPLE_HUNTS = [
    ("Troll Cave", 1),
    ("Elf", 8),
    ("Amazon Camp", 9),
    ("Hydra", 100),
    ("Grim Reaper", 130),
    ("Dark Thais", 800),
]


def _sample_hunts_cache():
    hunts = [
        {
            "index": i + 1,
            "name": name,
            "level": level,
            "raw_level": f"lvl {level}",
            "type": "EXP",
        }
        for i, (name, level) in enumerate(_SAMPLE_HUNTS)
    ]
    for i in range(len(hunts), 85):
        hunts.append(
            {
                "index": i + 1,
                "name": f"Hunt Exemplo {i + 1}",
                "level": 10 + i,
                "raw_level": f"lvl {10 + i}",
                "type": "EXP",
            }
        )
    return hunts


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Redireciona config_user.json e autoboss_preset.json para arquivos temporários."""
    monkeypatch.setattr(settings_module, "SETTINGS_FILE", tmp_path / "config_user.json")
    monkeypatch.setattr(settings_module, "_cached_settings", None)
    monkeypatch.setattr(autoboss_scheduler, "PRESET_FILE", tmp_path / "autoboss_preset.json")

    hunts_cache_file = tmp_path / "hunts_cache.json"
    hunts_cache_file.write_text(
        json.dumps(_sample_hunts_cache(), ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(hunts_module, "HUNTS_CACHE_FILE", hunts_cache_file)
    monkeypatch.setattr(hunts_module, "_cached_hunts", None)
    yield
    monkeypatch.setattr(settings_module, "_cached_settings", None)
    monkeypatch.setattr(hunts_module, "_cached_hunts", None)
