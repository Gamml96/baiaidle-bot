"""
Gerenciamento de níveis máximos conquistados por boss no AutoBoss.

Regras:
- Ao vencer um boss: salvar o nível conquistado (se for maior que o anterior).
- Ao morrer em um boss: bloquear o nível atual - SAFE_MARGIN para evitar morte
  repetida. O bloqueio NÃO é removido automaticamente ao vencer no nível seguro
  (senão o bot voltaria a tentar o máximo e morreria de novo).
- Usuário controla o comportamento via preset:
  - "max"  -> tenta o máximo disponível, respeitando bloqueio. Re-selecionar
             "max" explicitamente limpa o bloqueio e libera nova tentativa.
  - "min"  -> usa o mínimo disponível no jogo
  - número -> usa esse nível específico (limitado ao bloqueio, se houver)
  - None/padrão -> usa o último nível salvo; se não houver, mantém o padrão
"""

from baiaidle.settings import get_setting, set_setting

# Margem de segurança: ao morrer, salva (nivel_tentado - SAFE_MARGIN)
# Valor 1 = recua apenas um nível em relação ao que matou (ex: morreu no 350,
# próxima tentativa limitada ao 349).
SAFE_MARGIN = 1

MAX_LEVELS_KEY = "autoboss_max_levels"
BLOCKED_LEVELS_KEY = "autoboss_blocked_levels"
BOSS_NAMES_KEY = "autoboss_boss_names"


def _get_dict(key: str) -> dict[str, int]:
    data = get_setting(key, {})
    if isinstance(data, dict):
        return data
    return {}


def _set_dict(key: str, data: dict[str, int]) -> None:
    set_setting(key, data)


def remember_boss_names(bosses) -> None:
    """
    Guarda o mapa índice -> nome dos bosses lidos do jogo.
    Permite limpar bloqueios por índice (ex: /setbossdiff 1 max).
    """
    mapping = _get_dict(BOSS_NAMES_KEY)
    changed = False
    for boss in bosses or []:
        index = getattr(boss, "index", None)
        name = getattr(boss, "name", None)
        if index is None or not name:
            continue
        key = str(index)
        if mapping.get(key) != name:
            mapping[key] = name
            changed = True
    if changed:
        _set_dict(BOSS_NAMES_KEY, mapping)


def resolve_boss_name(boss_key: str | int) -> str:
    """Resolve um índice numérico para o nome do boss, quando conhecido."""
    key_str = str(boss_key).strip()
    if not key_str.isdigit():
        return key_str
    return _get_dict(BOSS_NAMES_KEY).get(key_str, key_str)


def get_saved_level(boss_name: str) -> int | None:
    """Retorna o último nível conquistado para o boss."""
    return _get_dict(MAX_LEVELS_KEY).get(boss_name)


def get_blocked_level(boss_name: str) -> int | None:
    """Retorna o nível bloqueado (máximo permitido após mortes)."""
    return _get_dict(BLOCKED_LEVELS_KEY).get(boss_name)


def record_victory(boss_name: str, level: int) -> int:
    """
    Registra uma vitória no nível informado.
    Atualiza o máximo conquistado.

    Importante: vencer no nível SEGURO (abaixo do bloqueio) NÃO remove o
    bloqueio. Caso contrário, com o preset em "max", o bot voltaria a tentar
    o nível que matou na execução seguinte. O bloqueio só é removido quando o
    usuário re-seleciona "max" (ver autoboss_scheduler) ou usa /bosslevels reset.

    Exceção: se a vitória ocorreu acima do bloqueio (nível que antes matava),
    o bloqueio deixou de ser relevante e é removido.
    Retorna o novo máximo.
    """
    max_levels = _get_dict(MAX_LEVELS_KEY)
    previous = max_levels.get(boss_name, 0)

    if level > previous:
        max_levels[boss_name] = level
        _set_dict(MAX_LEVELS_KEY, max_levels)

    blocked = _get_dict(BLOCKED_LEVELS_KEY)
    if boss_name in blocked and level > blocked[boss_name]:
        del blocked[boss_name]
        _set_dict(BLOCKED_LEVELS_KEY, blocked)

    return max_levels.get(boss_name, level)


def record_defeat(boss_name: str, attempted_level: int) -> int:
    """
    Registra uma morte no nível informado.
    Bloqueia tentativas acima de (attempted_level - SAFE_MARGIN).
    Retorna o novo limite bloqueado.
    """
    blocked = _get_dict(BLOCKED_LEVELS_KEY)
    safe_level = max(1, attempted_level - SAFE_MARGIN)

    # Mantém o bloqueio MAIS conservador já existente
    current_block = blocked.get(boss_name)
    if current_block is None or safe_level < current_block:
        blocked[boss_name] = safe_level
        _set_dict(BLOCKED_LEVELS_KEY, blocked)

    return blocked[boss_name]


def resolve_target_level(
    boss_name: str,
    requested: int | str | None,
    game_max: int | None = None,
    game_min: int | None = None,
) -> int | str | None:
    """
    Resolve qual dificuldade usar para o boss.

    requested: "max", "min", número, ou None (padrão do preset)
    game_max/game_min: limites disponíveis no modal do jogo (se conhecidos)

    Retorna:
      "max"    -> pedir ao jogo o máximo (somente sem bloqueio)
      "min"    -> pedir ao jogo o mínimo
      int      -> nível específico (respeitando o bloqueio de segurança)
      None     -> manter o padrão do jogo
    """
    # Aceita números vindos como texto (ex: "4"), normalizando para int.
    if isinstance(requested, str):
        stripped = requested.strip()
        if stripped.isdigit():
            requested = int(stripped)

    saved = get_saved_level(boss_name)
    blocked = get_blocked_level(boss_name)

    # Usuário pediu o máximo. Se existe bloqueio de morte anterior, o preset "max"
    # foi configurado ANTES da morte: respeitamos o limite para não morrer de novo.
    # Para forçar o máximo novamente, o usuário re-seleciona "max" (comando
    # limpa o bloqueio) ou limpa o histórico com /bosslevels reset.
    if requested == "max" or requested == "maior":
        if blocked is not None:
            return blocked
        return "max"

    # Usuário pediu o mínimo -> usa o mínimo do jogo
    if requested == "min" or requested == "menor":
        return "min"

    # Usuário definiu um número específico
    if isinstance(requested, int):
        # Ainda aplicamos o bloqueio por segurança
        if blocked is not None and requested > blocked:
            print(
                f"[AutoBoss Levels] '{boss_name}': nível {requested} bloqueado "
                f"por morte anterior. Usando limite {blocked}."
            )
            return blocked
        return requested

    # Sem pedido explícito (padrão): usa nível salvo, respeitando bloqueio
    if saved is not None:
        target = saved
        if blocked is not None and target > blocked:
            target = blocked
        return target

    # Nunca lutou contra esse boss -> mantém padrão do jogo
    return None


def clear_boss_level(boss_name: str) -> None:
    """Remove todo o histórico de nível de um boss."""
    max_levels = _get_dict(MAX_LEVELS_KEY)
    blocked = _get_dict(BLOCKED_LEVELS_KEY)

    changed = False
    if boss_name in max_levels:
        del max_levels[boss_name]
        changed = True
    if boss_name in blocked:
        del blocked[boss_name]
        changed = True

    if changed:
        _set_dict(MAX_LEVELS_KEY, max_levels)
        _set_dict(BLOCKED_LEVELS_KEY, blocked)


def get_level_status(boss_name: str) -> dict:
    """Retorna o status de nível de um boss para exibição."""
    return {
        "saved": get_saved_level(boss_name),
        "blocked": get_blocked_level(boss_name),
    }


def get_all_level_statuses() -> dict[str, dict]:
    """
    Retorna o status de todos os bosses que possuem máximo salvo ou bloqueio.
    Inclui bosses que só têm bloqueio (primeira tentativa já resultou em morte).
    """
    max_levels = _get_dict(MAX_LEVELS_KEY)
    blocked = _get_dict(BLOCKED_LEVELS_KEY)
    names = sorted(set(max_levels) | set(blocked))
    return {
        name: {
            "saved": max_levels.get(name),
            "blocked": blocked.get(name),
        }
        for name in names
    }


def format_level_status(boss_name: str) -> str:
    """Formata o status de nível para exibição no Telegram."""
    status = get_level_status(boss_name)
    saved = status["saved"]
    blocked = status["blocked"]

    parts = []
    if saved is not None:
        parts.append(f"🏆 Máx: {saved}")
    if blocked is not None:
        parts.append(f"🔒 Limite: {blocked}")

    if not parts:
        return "_sem histórico_"
    return " · ".join(parts)
