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


def _parse_json_val(result):
    val = extract_execute_result(result)
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return None
    if isinstance(val, dict):
        return val
    return None


async def get_worldboss_overlay_details(tab) -> dict | None:
    """
    Lê os campos estruturados do overlay #worldboss-overlay:
      - name (.wbk-name)
      - sub (.wbk-sub) → entradas livres, 'foge em ...' ou HP durante a luta
      - hp_pct (.wbk-val) → 'XX%'
      - extra (.wbk-kv) → ex.: Tempo / Seu dano durante a luta
    Retorna None se o overlay não existir ou não estiver visível.
    """
    if not tab:
        return None
    js = """
    (() => {
        const el = document.getElementById('worldboss-overlay');
        if (!el) return JSON.stringify(null);
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        const visible = rect.width > 0 && rect.height > 0 &&
            style.display !== 'none' && style.visibility !== 'hidden' &&
            style.opacity !== '0';
        if (!visible) return JSON.stringify(null);
        const txt = (sel) => {
            const n = el.querySelector(sel);
            return n ? (n.textContent || n.innerText || '').trim() : '';
        };
        const extra = {};
        el.querySelectorAll('.wbk-kv').forEach(kv => {
            const lbl = kv.querySelector('.wbk-kv-lbl');
            const val = kv.querySelector('.gtk-count');
            const k = lbl ? (lbl.textContent || '').trim() : '';
            const v = val ? (val.textContent || '').trim() : '';
            if (k) extra[k] = v;
        });
        return JSON.stringify({
            visible: true,
            name: txt('.wbk-name'),
            sub: txt('.wbk-sub'),
            hp_pct: txt('.wbk-val'),
            extra,
            raw_text: (el.innerText || '').trim().slice(0, 500),
        });
    })()
    """
    try:
        return _parse_json_val(await tab.execute_script(js))
    except Exception:
        return None


async def open_worldboss_modal(tab, timeout: float = 5.0) -> bool:
    """Abre #worldboss-modal clicando em #worldboss-overlay .wbk-row."""
    if not tab:
        return False
    js_click = """
    (() => {
        const existing = document.getElementById('worldboss-modal');
        if (existing && !existing.classList.contains('hidden')) {
            return JSON.stringify({ ok: true, already_open: true });
        }
        const row = document.querySelector('#worldboss-overlay .wbk-row')
            || document.getElementById('worldboss-overlay');
        if (!row) {
            return JSON.stringify({ ok: false, error: 'Overlay #worldboss-overlay não encontrado.' });
        }
        row.click();
        return JSON.stringify({ ok: true, already_open: false });
    })()
    """
    try:
        clicked = _parse_json_val(await tab.execute_script(js_click))
    except Exception:
        return False
    if not clicked or not clicked.get("ok"):
        return False

    start = asyncio.get_running_loop().time()
    js_check = """
    (() => {
        const m = document.getElementById('worldboss-modal');
        if (!m || m.classList.contains('hidden')) return JSON.stringify({ open: false });
        const ready = !!m.querySelector('.wb-boss, .wb-idle');
        return JSON.stringify({ open: true, ready });
    })()
    """
    while True:
        try:
            st = _parse_json_val(await tab.execute_script(js_check))
        except Exception:
            st = None
        if st and st.get("open") and st.get("ready"):
            return True
        if asyncio.get_running_loop().time() - start >= timeout:
            return bool(st and st.get("open"))
        await asyncio.sleep(0.25)


async def close_worldboss_modal(tab) -> bool:
    """Fecha #worldboss-modal se estiver aberto."""
    if not tab:
        return False
    js = """
    (() => {
        const m = document.getElementById('worldboss-modal');
        if (!m || m.classList.contains('hidden')) return true;
        const btn = m.querySelector('.im-closebtn');
        if (btn) { btn.click(); return true; }
        return false;
    })()
    """
    try:
        return bool(extract_execute_result(await tab.execute_script(js)))
    except Exception:
        return False


async def get_worldboss_modal_status(
    tab,
    auto_open: bool = True,
    close_after: bool = True,
    timeout: float = 5.0,
) -> dict:
    """
    Lê os detalhes completos do modal #worldboss-modal:
      - ok, active, state, idle_text
      - name, when, hp_pct, entries, best_damage, req
      - can_enter, button_text, reason, next_at
    """
    if not tab:
        return {"ok": False, "error": "Navegador não conectado."}

    opened_here = False
    if auto_open:
        is_open_js = """
        (() => {
            const m = document.getElementById('worldboss-modal');
            return !!(m && !m.classList.contains('hidden'));
        })()
        """
        try:
            was_open = bool(extract_execute_result(await tab.execute_script(is_open_js)))
        except Exception:
            was_open = False
        if not was_open:
            opened_here = await open_worldboss_modal(tab, timeout=timeout)
            if not opened_here:
                return {
                    "ok": False,
                    "active": False,
                    "error": "Overlay de World Boss não está visível (nenhum chefe ativo agora).",
                }

    js_read = """
    (() => {
        const m = document.getElementById('worldboss-modal');
        if (!m || m.classList.contains('hidden')) {
            return JSON.stringify({ ok: false, error: 'Modal #worldboss-modal fechado.' });
        }
        const txt = (sel, root = m) => {
            const n = root.querySelector(sel);
            return n ? (n.textContent || n.innerText || '').trim() : '';
        };
        const boss = m.querySelector('.wb-boss');
        const idle = m.querySelector('.wb-idle');
        if (!boss) {
            return JSON.stringify({
                ok: true,
                active: false,
                state: 'idle',
                idle_text: idle ? (idle.textContent || '').trim() : 'Nenhum chefe solto no mundo agora.',
                can_enter: false,
            });
        }
        const state = boss.dataset.state || '';
        const btn = m.querySelector('.wb-cta button');
        const canEnter = !!(btn && !btn.disabled && state === 'active');
        return JSON.stringify({
            ok: true,
            active: state === 'active',
            state,
            name: txt('.wb-name', boss),
            when: txt('.wb-when', boss),
            hp_pct: txt('.wb-hp b', boss),
            entries: txt('.wb-time .wb-hp b'),
            best_damage: txt('.wb-me'),
            req: txt('.wb-req'),
            can_enter: canEnter,
            button_text: btn ? (btn.textContent || '').trim() : '',
            reason: btn ? (btn.dataset.reason || '') : '',
            next_at: btn && btn.dataset.nextAt ? Number(btn.dataset.nextAt) : 0,
        });
    })()
    """
    try:
        data = _parse_json_val(await tab.execute_script(js_read)) or {
            "ok": False,
            "error": "Falha ao ler #worldboss-modal.",
        }
    except Exception as exc:
        data = {"ok": False, "error": f"Erro ao ler World Boss: {exc}"}

    if opened_here and close_after:
        await close_worldboss_modal(tab)

    return data


async def enter_worldboss(tab, close_on_fail: bool = True) -> dict:
    """
    Abre #worldboss-modal, verifica se o botão .wb-cta button está liberado
    e clica para iniciar a luta no World Boss.
    """
    if not tab:
        return {"ok": False, "message": "Navegador não conectado."}

    status = await get_worldboss_modal_status(tab, auto_open=True, close_after=False)
    if not status.get("ok"):
        return {
            "ok": False,
            "message": status.get("error") or "Não foi possível abrir o World Boss.",
            "status": status,
        }
    if not status.get("active"):
        if close_on_fail:
            await close_worldboss_modal(tab)
        return {
            "ok": False,
            "message": status.get("idle_text") or "Nenhum World Boss ativo agora.",
            "status": status,
        }
    if not status.get("can_enter"):
        if close_on_fail:
            await close_worldboss_modal(tab)
        btn_txt = status.get("button_text") or "Entrada indisponível"
        return {
            "ok": False,
            "message": f"Não foi possível entrar em {status.get('name') or 'World Boss'}: {btn_txt}",
            "reason": status.get("reason", ""),
            "next_at": status.get("next_at", 0),
            "status": status,
        }

    js_enter = """
    (() => {
        const btn = document.querySelector('#worldboss-modal .wb-cta button');
        if (!btn) return JSON.stringify({ ok: false, error: 'Botão Entrar não encontrado.' });
        if (btn.disabled) {
            return JSON.stringify({
                ok: false,
                error: (btn.textContent || '').trim() || 'Botão Entrar desabilitado.',
            });
        }
        btn.click();
        return JSON.stringify({ ok: true, button_text: (btn.textContent || '').trim() });
    })()
    """
    try:
        clicked = _parse_json_val(await tab.execute_script(js_enter))
    except Exception as exc:
        if close_on_fail:
            await close_worldboss_modal(tab)
        return {"ok": False, "message": f"Erro ao clicar em Entrar: {exc}", "status": status}

    if not clicked or not clicked.get("ok"):
        if close_on_fail:
            await close_worldboss_modal(tab)
        return {
            "ok": False,
            "message": (clicked or {}).get("error") or "Falha ao clicar em Entrar.",
            "status": status,
        }

    # Aguarda um instante para capturar possível toast de erro do servidor
    await asyncio.sleep(1.0)
    js_toast = """
    (() => {
        const items = Array.from(document.querySelectorAll('.log-toast, .toast, .banner'))
            .map(el => (el.innerText || el.textContent || '').trim())
            .filter(Boolean);
        return JSON.stringify(items.slice(-3));
    })()
    """
    toasts = []
    try:
        t_val = _parse_json_val(await tab.execute_script(js_toast))
        if isinstance(t_val, list):
            toasts = t_val
    except Exception:
        pass

    boss_name = status.get("name") or "World Boss"
    msg = f"Entrada enviada para *{boss_name}* ({clicked.get('button_text', 'Entrar')})."
    err_markers = (
        "stamina insuficiente",
        "já está numa sala",
        "trocando o time",
        "não deu para entrar",
        "aguarde o intervalo",
        "acabaram",
        "não aceita mais",
        "nível",
        "assinantes",
        "nova demais",
    )
    err_toast = next(
        (t for t in reversed(toasts) if any(k in t.lower() for k in err_markers)),
        None,
    )
    if err_toast:
        return {
            "ok": False,
            "message": f"Servidor recusou entrada em *{boss_name}*: {err_toast}",
            "status": status,
        }

    return {
        "ok": True,
        "message": msg,
        "boss_name": boss_name,
        "button_text": clicked.get("button_text", ""),
        "status": status,
    }