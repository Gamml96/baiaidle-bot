import asyncio
import json

OVERLAY_FRIENDLY_NAMES = {
    "conn-overlay": "🔌 Conexão Perdida",
    "queue-overlay": "⏳ Fila de Entrada",
    "maint-overlay": "🛠️ Manutenção do Servidor",
    "training-overlay": "🧘‍♂️ Treino Online",
    "halloween-overlay": "🎃 Invasão Halloween",
    "guildtask-overlay": "🎯 Task da Guilda",
    "bestiarytrack-overlay": "📖 Bestiário",
    "bptrack-overlay": "🎟️ Battle Pass",
    "autocollect-overlay": "🎒 Auto-Coleta",
    "fishing-overlay": "🎣 Pesca",
    "event-banner": "🎉 Banner de Evento",
    "events-group": "🎊 Grupo de Eventos",
    "events-list": "📋 Lista de Eventos",
    "daily-notice": "🎁 Recompensa Diária",
    "event-modal": "📢 Modal de Evento",
    "worldboss-overlay": "👹 World Boss",
    "guildboss-overlay": "⚔️ Guild Boss",
    "dominion-overlay": "🏰 Dominion",
    "seasonal-overlay": "🍂 Evento Sazonal",
}


def get_friendly_overlay_name(overlay_id: str) -> str:
    """Retorna um nome amigável e legível para o identificador do overlay."""
    return OVERLAY_FRIENDLY_NAMES.get(overlay_id, overlay_id)


def extract_execute_result(result):
    try:
        return result["result"]["result"].get("value")
    except (TypeError, KeyError, AttributeError):
        return result


async def get_overlay_states(tab) -> dict:
    """
    Lê a visibilidade e o texto dos overlays principais do jogo:
    conexão, fila de entrada, manutenção, treino, halloween, guild task,
    bestiary track, bp track, auto-collect, pesca, banner de eventos,
    grupo/lista de eventos e aviso de daily.
    """
    if not tab:
        return {}

    js = """
    (() => {
        const ids = [
            'conn-overlay', 'queue-overlay', 'maint-overlay', 'training-overlay',
            'halloween-overlay', 'guildtask-overlay', 'bestiarytrack-overlay',
            'bptrack-overlay', 'autocollect-overlay', 'fishing-overlay',
            'event-banner', 'events-group', 'events-list', 'daily-notice',
            'worldboss-overlay', 'guildboss-overlay', 'dominion-overlay',
            'seasonal-overlay'
        ];
        const out = {};
        for (const id of ids) {
            const el = document.getElementById(id);
            if (!el) { out[id] = { found: false, visible: false, text: '' }; continue; }
            const rect = el.getBoundingClientRect();
            const style = window.getComputedStyle(el);
            const visible = rect.width > 0 && rect.height > 0 &&
                style.display !== 'none' && style.visibility !== 'hidden' &&
                style.opacity !== '0';
            out[id] = { found: true, visible, text: (el.innerText || '').trim().slice(0, 500) };
        }
        // event-modal
        const em = document.getElementById('event-modal');
        if (em) {
            const rect = em.getBoundingClientRect();
            const style = window.getComputedStyle(em);
            const visible = rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
            out['event-modal'] = { found: true, visible, text: (em.innerText || '').trim().slice(0, 1000) };
        } else {
            out['event-modal'] = { found: false, visible: false, text: '' };
        }
        return JSON.stringify(out);
    })()
    """
    try:
        res = await tab.execute_script(js)
        val = extract_execute_result(res)
        if isinstance(val, str):
            return json.loads(val)
        if isinstance(val, dict):
            return val
    except Exception:
        pass
    return {}


def is_connection_lost(states: dict) -> bool:
    return bool(states.get("conn-overlay", {}).get("visible"))


def is_in_queue(states: dict) -> bool:
    return bool(states.get("queue-overlay", {}).get("visible"))


def is_maintenance(states: dict) -> bool:
    return bool(states.get("maint-overlay", {}).get("visible"))


def is_training_overlay(states: dict) -> bool:
    return bool(states.get("training-overlay", {}).get("visible"))


def is_halloween_overlay(states: dict) -> bool:
    return bool(states.get("halloween-overlay", {}).get("visible"))


def is_guild_task_overlay(states: dict) -> bool:
    return bool(states.get("guildtask-overlay", {}).get("visible"))


def has_active_event(states: dict) -> bool:
    """Detecta se há um evento ativo (banner, lista de eventos, World Boss ou overlays de evento visíveis com conteúdo)."""
    banner = states.get("event-banner", {})
    group = states.get("events-group", {})
    lst = states.get("events-list", {})
    wb = states.get("worldboss-overlay", {})
    if banner.get("visible") and banner.get("text"):
        return True
    if group.get("visible") and group.get("text"):
        return True
    if lst.get("visible") and lst.get("text"):
        return True
    if wb.get("visible") and wb.get("text"):
        return True
    return False


def get_event_text(states: dict) -> str:
    for key in ("event-banner", "events-list", "events-group"):
        info = states.get(key, {})
        if info.get("visible") and info.get("text"):
            return info["text"]
    wb = states.get("worldboss-overlay", {})
    if wb.get("visible") and wb.get("text"):
        return wb["text"]
    return ""


def get_worldboss_info(states: dict) -> dict | None:
    """
    Extrai os dados do World Boss do overlay (#worldboss-overlay).
    Estrutura esperada:
      .gtk-hdr          → "World Boss"
      .wbk-name         → nome do chefe (ex.: "The Mutated Pumpkin")
      .wbk-sub          → tempo (ex.: "foge em 36min")
      .wbk-val          → HP% (ex.: "0%")
    Retorna None quando o overlay não está visível.
    """
    wb = states.get("worldboss-overlay", {})
    if not wb.get("visible") or not wb.get("text"):
        return None
    return {
        "raw_text": wb.get("text", ""),
        "visible": True,
    }


def get_all_event_overlays(states: dict) -> list[dict]:
    """
    Lista todos os overlays de evento visíveis com seus textos.
    Usado para mostrar um resumo completo na seção de eventos do Telegram.
    """
    event_ids = [
        "worldboss-overlay", "guildboss-overlay", "dominion-overlay",
        "seasonal-overlay", "halloween-overlay",
    ]
    out = []
    for eid in event_ids:
        info = states.get(eid, {})
        if info.get("visible") and info.get("text"):
            out.append({
                "id": eid,
                "nome": OVERLAY_FRIENDLY_NAMES.get(eid, eid),
                "texto": info.get("text", ""),
            })
    return out


async def wait_for_connection_restore(tab, timeout: float = 60) -> bool:
    """Aguarda o overlay de conexão perdida desaparecer (reconexão)."""
    if not tab:
        return False
    start = asyncio.get_running_loop().time()
    while True:
        states = await get_overlay_states(tab)
        if not is_connection_lost(states):
            return True
        if asyncio.get_running_loop().time() - start >= timeout:
            return False
        await asyncio.sleep(2)


async def wait_for_queue_exit(tab, timeout: float = 300) -> bool:
    """Aguarda sair da fila de entrada."""
    if not tab:
        return False
    start = asyncio.get_running_loop().time()
    while True:
        states = await get_overlay_states(tab)
        if not is_in_queue(states):
            return True
        if asyncio.get_running_loop().time() - start >= timeout:
            return False
        await asyncio.sleep(3)