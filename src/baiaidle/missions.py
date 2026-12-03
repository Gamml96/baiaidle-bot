"""
Fonte única de verdade para "missão ativa que exige uma hunt específica".

O Codex Focus, o loop de vendas (run_sell) e o fluxo de Auto Missões todos
precisam saber a mesma coisa: existe alguma obrigação de caçada (Task da Guilda
ou Missão de Entrega do Passe) que NÃO pode ser sobrescrita pelo Codex?

Regra de prioridade (caça que NÃO pode ser substituída):
  1. Missão de ENTREGA do Passe de Batalha (bp_delivery_item/bp_delivery_hunt)
  2. Task da Guilda em andamento (rastreada no HUD ou persistida em settings)

Missões de KILL do Passe NÃO bloqueiam: elas contabilizam em qualquer caçada,
então o Codex pode escolher a hunt livremente enquanto elas avançam.

Este módulo não importa `codex` nem `sell` de propósito, para evitar ciclos.
"""

import asyncio
import time
from typing import Any, Dict, Optional

from baiaidle.settings import get_setting, set_setting
from baiaidle.hunts import get_hunt_info

# Persistência da última task da Guilda aceita/rastreada pelo bot.
# Garante que a guarda continue válida mesmo quando o HUD não consegue
# interpretar a caixinha de progresso (ex: texto "Pronta para entregar").
ACTIVE_GUILD_TASK_KEY = "active_guild_task"

# A entrega do Passe é a prioridade máxima, então uma entrada desatualizada
# (entrega feita manualmente no jogo, sem passar pelo bot) travaria a hunt
# para sempre. Registros mais antigos que BP_MAX_AGE_SECONDS são revalidados
# uma única vez; registros recentes são confiados, para não abrir o modal do
# Passe a cada iteração do loop de vendas.
BP_MAX_AGE_SECONDS = 6 * 3600.0
_bp_revalidated: set[str] = set()


def normalize_hunt_name(hunt_name: str | None) -> Optional[str]:
    """Resolve um nome de hunt para o nome canônico do cache (sem alterar o original desconhecido)."""
    if not hunt_name:
        return None
    info = get_hunt_info(hunt_name)
    if info and info.get("name"):
        return info["name"]
    return hunt_name


async def _bp_delivery_still_pending(tab, item_name: str) -> bool:
    """
    Confirma se a missão de entrega do Passe ainda prende a hunt.

    Registros recentes são confiados sem abrir o modal do Passe: esta função é
    chamada pelo resolve_priority_hunt em vários caminhos de navegação (retorno
    da cidade, pós-treino), e abrir um modal no meio de uma troca de hunt pode
    interferir na própria navegação.

    Registros antigos (risco real de staleness: entrega feita manualmente no
    jogo, ou bot reiniciado depois de entregar) são revalidados uma única vez
    por item por sessão.
    """
    saved_at = get_setting("bp_delivery_at", 0) or 0
    try:
        age = time.time() - float(saved_at)
    except (TypeError, ValueError):
        age = BP_MAX_AGE_SECONDS

    if age < BP_MAX_AGE_SECONDS:
        return True

    if item_name in _bp_revalidated:
        # Já revalidamos neste sessão e a entrega continua registrada.
        return True
    _bp_revalidated.add(item_name)

    try:
        from baiaidle.battlepass import get_battlepass_delivery_progress

        check = await get_battlepass_delivery_progress(tab, item_name)
    except Exception as e:
        print(f"[Missions] Aviso ao revalidar entrega do Passe '{item_name}': {e}")
        return True

    if check is None:
        # Não foi possível ler o Passe: mantemos a guarda, mas registramos.
        print(f"[Missions] Entrega '{item_name}' não localizada no Passe; mantendo a guarda.")
        return True

    if check.get("ready"):
        return False

    # Ainda pendente: renova o registro para não revalidar a cada iteração.
    set_setting("bp_delivery_at", time.time())
    return True


def set_active_guild_task(task_name: str | None, category: str | None = None, hunt_name: str | None = None) -> None:
    """Registra a task da Guilda que atualmente prende a party a uma hunt."""
    if not task_name:
        clear_active_guild_task()
        return
    set_setting(
        ACTIVE_GUILD_TASK_KEY,
        {
            "name": task_name,
            "category": category or "",
            "hunt": hunt_name or task_name,
        },
    )


def clear_active_guild_task() -> None:
    """Limpa a task da Guilda registrada (entregue, finalizada ou abandonada)."""
    set_setting(ACTIVE_GUILD_TASK_KEY, None)


def get_active_guild_task() -> Optional[Dict[str, Any]]:
    """Lê a task da Guilda persistida, validando o formato."""
    data = get_setting(ACTIVE_GUILD_TASK_KEY, None)
    if isinstance(data, dict) and data.get("name"):
        return data
    return None


async def get_blocking_mission(tab) -> Optional[Dict[str, Any]]:
    """
    Determina se existe uma missão ativa que exige permanecer em uma hunt específica.

    Retorna None quando nenhuma missão prende a hunt (o Codex pode redirecionar).
    Caso contrário retorna:
        {
            "kind": "bp_delivery" | "guild_task",
            "label": texto legível para logs/Telegram,
            "hunt": nome da hunt exigida (pode ser None para task sem mapeamento),
        }
    """
    # ============================================================
    # 1. MISSÃO DE ENTREGA DO PASSE (caça dirigida por item)
    # ============================================================
    bp_item = (get_setting("bp_delivery_item", "") or "").strip()
    bp_hunt = (get_setting("bp_delivery_hunt", "") or "").strip()

    if bp_item and bp_hunt and "(boss)" not in bp_hunt.lower():
        if await _bp_delivery_still_pending(tab, bp_item):
            hunt = normalize_hunt_name(bp_hunt)
            return {
                "kind": "bp_delivery",
                "label": f"Entrega do Passe ({bp_item}) em {hunt}",
                "hunt": hunt,
            }
        # Revalidação mostrou que a entrega não está mais pendente:
        # limpa o rastreamento para não travar a hunt indefinidamente.
        set_setting("bp_delivery_item", "")
        set_setting("bp_delivery_hunt", "")

    # ============================================================
    # 2. TASK DA GUILDA EM ANDAMENTO (HUD)
    # ============================================================
    task_data = None
    try:
        from baiaidle.guild import get_tracked_task_progress

        task_data = await get_tracked_task_progress(tab)
    except Exception as e:
        print(f"[Missions] Aviso ao ler task da Guilda no HUD: {e}")

    if task_data:
        if task_data.get("finished"):
            # Task concluída: a guarda cai e a registry é limpa na entrega.
            clear_active_guild_task()
        else:
            task_name = task_data.get("name") or ""
            hunt = normalize_hunt_name(task_name)
            # Reafirma a registry para o caso de o bot ter sido reiniciado
            # no meio de uma task.
            set_active_guild_task(task_name, task_data.get("category"), hunt)
            progress = ""
            current = task_data.get("current")
            maximum = task_data.get("max")
            if current is not None and maximum:
                progress = f" {current}/{maximum}"
            return {
                "kind": "guild_task",
                "label": f"Task da Guilda ({task_name}{progress})",
                "hunt": hunt,
            }

    # ============================================================
    # 3. FALLBACK: task persistida (HUD ilegível ou bot reiniciado)
    # ============================================================
    saved_task = get_active_guild_task()
    if saved_task:
        hunt = normalize_hunt_name(saved_task.get("hunt") or saved_task.get("name"))
        return {
            "kind": "guild_task",
            "label": f"Task da Guilda ({saved_task.get('name')})",
            "hunt": hunt,
        }

    return None


async def hunt_matches_mission(current_hunt: str | None, mission: Dict[str, Any]) -> bool:
    """Verifica se a caçada atual já é a hunt exigida pela missão bloqueante."""
    required = mission.get("hunt")
    if not required or not current_hunt:
        return False
    cur = (current_hunt or "").strip().lower()
    req = (required or "").strip().lower()
    return req in cur or cur in req


async def wait_for_blocking_mission_release(tab, poll_seconds: float = 20.0, timeout: float = 900.0) -> bool:
    """
    Aguarda a missão bloqueante ser concluída (entregue/finalizada), devolvendo
    o controle do Codex apenas quando a hunt ficar livre.
    """
    waited = 0.0
    while waited < timeout:
        mission = await get_blocking_mission(tab)
        if mission is None:
            return True
        await asyncio.sleep(min(poll_seconds, timeout - waited))
        waited += poll_seconds
    return await get_blocking_mission(tab) is None
