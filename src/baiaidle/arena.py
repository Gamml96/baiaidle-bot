"""
Módulo de Automação da Arena (PvP) do Baiak Idle.

Responsável por:
- Abrir o menu da Arena
- Verificar/comprar cargas de ataque
- Iniciar luta (matchmaking automático)
- Desafiar amigo (VIP)
- Ver status (elo, liga, próximo rank)
"""

import asyncio
import json

from baiaidle.settings import get_setting, set_setting


ARENA_CACHE_KEY = "arena_state"


def log_arena(msg: str):
    print(f"[Arena] {msg}")


def extract_execute_result(result):
    try:
        return result["result"]["result"].get("value")
    except (TypeError, KeyError, AttributeError):
        return result


def parse_json_result(result):
    value = extract_execute_result(result)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


# ============================================================
# NAVEGAÇÃO
# ============================================================

async def open_arena_tab(tab, timeout: float = 8.0) -> bool:
    """
    Abre a aba da Arena e aguarda o modal carregar.
    Retorna True se o modal da Arena estiver visível.
    """
    log_arena("Abrindo Arena...")
    
    # Clica na tab da Arena
    res = await tab.execute_script("""
    (() => { const b = document.getElementById('tab-arena'); if (b) { b.click(); return b.id; } return null; })()
    """)
    if not extract_execute_result(res):
        log_arena("Botão da Arena não encontrado.")
        return False
    
    await asyncio.sleep(1.5)
    
    # Aguarda modal abrir
    start = asyncio.get_running_loop().time()
    while (asyncio.get_running_loop().time() - start) < timeout:
        st = parse_json_result(await tab.execute_script("""
        (() => {
            const m = document.getElementById('arena-modal-body');
            return JSON.stringify({ 
                visible: m && m.offsetParent !== null,
                cls: m?.className || '',
            });
        })()
        """))
        if isinstance(st, dict) and st.get("visible"):
            await asyncio.sleep(0.3)
            return True
        await asyncio.sleep(0.2)
    
    log_arena("Aviso: Modal da Arena não abriu a tempo.")
    return False


async def close_arena_modal(tab):
    """Fecha o modal da Arena."""
    await tab.execute_script("""
    (() => {
        const m = document.getElementById('arena-modal-body');
        if (m) m.classList.add('hidden');
        return true;
    })()
    """)
    await asyncio.sleep(0.3)


# ============================================================
# LEITURA DE STATUS
# ============================================================

async def read_arena_status(tab) -> dict | None:
    """
    Lê o status atual da Arena: elo, liga, próximo rank, W/D/E, cargas.
    """
    res = await tab.execute_script("""
    (() => {
        const m = document.getElementById('arena-modal-body');
        if (!m || m.offsetParent === null) return JSON.stringify({ok: false, reason: 'modal_hidden'});
        
        const rankNum = m.querySelector('.arena-elo-num')?.innerText || '0';
        const rankLeague = m.querySelector('.arena-elo-league')?.innerText || '';
        const nextLeague = m.querySelector('.arena-next b')?.innerText || '';
        const nextGap = m.querySelector('.arena-next-gap')?.innerText || '';
        const nextBar = m.querySelector('.arena-next-bar i')?.style?.width || '0%';
        
        const w = m.querySelector('.arena-wdl b:nth-of-type(1)')?.innerText || '0';
        const d = m.querySelector('.arena-wdl b:nth-of-type(2)')?.innerText || '0';
        const e = m.querySelector('.arena-wdl b:nth-of-type(3)')?.innerText || '0';
        
        // Attack button state
        const attackBtn = m.querySelector('.arena-btn.primary.big');
        const hasCharges = attackBtn && !attackBtn.disabled;
        const chargesText = attackBtn ? attackBtn.innerText.trim() : '';
        
        // Friend challenge
        const friendBtn = m.querySelector('.arena-btn:not(.primary):not(.arena-buy)');
        
        // Buy charge
        const buyBtn = m.querySelector('.arena-btn.arena-buy');
        const buyPrice = buyBtn ? buyBtn.innerText.trim() : '';
        
        // Active tab
        const activeTab = m.querySelector('.arena-navitem.on')?.getAttribute('data-tab') || '';
        
        return JSON.stringify({
            ok: true,
            elo: parseInt(rankNum),
            league: rankLeague,
            next_league: nextLeague,
            next_gap: parseInt(nextGap.replace('+', '')) || 0,
            next_progress: parseInt(nextBar.replace('%', '')) || 0,
            w: parseInt(w),
            d: parseInt(d),
            e: parseInt(e),
            has_charges: hasCharges,
            charges_text: chargesText,
            can_friend_challenge: !!friendBtn,
            buy_price: buyPrice,
            active_tab: activeTab,
        });
    })()
    """)
    data = parse_json_result(res)
    return data if isinstance(data, dict) and data.get("ok") else None


# ============================================================
# AÇÕES
# ============================================================

async def ensure_fight_tab(tab) -> bool:
    """Garante que a aba 'Lutar' (fight) está ativa."""
    res = await tab.execute_script("""
    (() => {
        const tab = document.querySelector('.arena-navitem[data-tab="fight"]');
        if (tab && !tab.classList.contains('on')) { tab.click(); return true; }
        return false;
    })()
    """)
    if extract_execute_result(res):
        await asyncio.sleep(0.5)
    return True


async def buy_attack_charge(tab) -> bool:
    """Compra uma carga de ataque (200kk)."""
    log_arena("Comprando carga de ataque...")
    res = await tab.execute_script("""
    (() => {
        const btn = document.querySelector('.arena-btn.arena-buy');
        if (btn && !btn.disabled) { btn.click(); return true; }
        return false;
    })()
    """)
    ok = bool(extract_execute_result(res))
    if ok:
        await asyncio.sleep(1.0)
    return ok


async def start_arena_fight(tab, buy_if_needed: bool = True) -> tuple[bool, str]:
    """
    Inicia uma luta na Arena (matchmaking automático).
    Se buy_if_needed=True e não houver cargas, compra uma (200kk).
    Retorna (sucesso, mensagem).
    """
    await ensure_fight_tab(tab)
    
    # Verifica estado do botão de ataque
    status = await read_arena_status(tab)
    if not status:
        return False, "Não foi possível ler status da Arena."
    
    if not status.get("has_charges"):
        if buy_if_needed:
            log_arena("Sem cargas de ataque. Comprando...")
            if not await buy_attack_charge(tab):
                return False, "Falha ao comprar carga de ataque."
            # Re-verifica
            status = await read_arena_status(tab)
            if not status or not status.get("has_charges"):
                return False, "Carga comprada mas botão ainda desabilitado."
        else:
            return False, "Sem cargas de ataque. Compre uma carga ou use buy_if_needed=True."
    
    # Clica no botão Atacar
    log_arena("Iniciando luta na Arena...")
    res = await tab.execute_script("""
    (() => {
        const btn = document.querySelector('.arena-btn.primary.big');
        if (btn && !btn.disabled) { btn.click(); return true; }
        return false;
    })()
    """)
    ok = bool(extract_execute_result(res))
    if ok:
        await asyncio.sleep(1.0)
        return True, "Luta iniciada com sucesso."
    return False, "Falha ao clicar no botão Atacar."


async def challenge_friend_vip(tab) -> tuple[bool, str]:
    """Desafia um amigo (requer VIP)."""
    log_arena("Desafiando amigo (VIP)...")
    await ensure_fight_tab(tab)
    res = await tab.execute_script("""
    (() => {
        const btn = document.querySelector('.arena-btn:not(.primary):not(.arena-buy)');
        if (btn && !btn.disabled) { btn.click(); return true; }
        return false;
    })()
    """)
    ok = bool(extract_execute_result(res))
    if ok:
        await asyncio.sleep(1.0)
        return True, "Desafio enviado para amigo."
    return False, "Falha ao desafiar amigo (VIP necessário?)."


async def switch_arena_tab(tab, tab_name: str) -> bool:
    """
    Troca para uma aba específica da Arena.
    tab_name: fight, history, shop, loadout, tactics, ranking
    """
    res = await tab.execute_script(f"""
    (() => {{
        const tab = document.querySelector('.arena-navitem[data-tab="{tab_name}"]');
        if (tab && !tab.classList.contains('on')) {{ tab.click(); return true; }}
        return false;
    }})()
    """)
    if extract_execute_result(res):
        await asyncio.sleep(0.5)
        return True
    return False


async def get_arena_history(tab, limit: int = 10) -> list:
    """Lê o histórico recente de lutas."""
    await switch_arena_tab(tab, "history")
    res = await tab.execute_script("""
    (() => {
        const items = Array.from(document.querySelectorAll('.arena-li.arena-hist'));
        return JSON.stringify(items.slice(0, 20).map(item => ({
            result: item.classList.contains('arena-win') ? 'win' : 
                    item.classList.contains('arena-loss') ? 'loss' : 'draw',
            opponent: item.querySelector('.arena-opponent')?.innerText || '',
            elo_change: item.querySelector('.arena-elo-change')?.innerText || '',
            time: item.querySelector('.arena-time')?.innerText || '',
        })));
    })()
    """)
    data = parse_json_result(res)
    return data if isinstance(data, list) else []


# ============================================================
# HIGH-LEVEL: FLUXO COMPLETO
# ============================================================

async def arena_quick_fight(tab, buy_charges: bool = True) -> tuple[bool, str]:
    """
    Fluxo rápido: abre Arena → garante aba Lutar → compra carga se necessário → ataca.
    Usado pelo bot para lutas rápidas.
    """
    if not await open_arena_tab(tab):
        return False, "Não foi possível abrir a Arena."
    
    try:
        result = await start_arena_fight(tab, buy_if_needed=buy_charges)
        return result
    finally:
        await close_arena_modal(tab)


# ============================================================
# CACHE / SETTINGS
# ============================================================

def load_arena_cache() -> dict:
    data = get_setting(ARENA_CACHE_KEY, {})
    return data if isinstance(data, dict) else {}


def save_arena_cache(data: dict):
    set_setting(ARENA_CACHE_KEY, data)


def update_arena_session(elo: int, league: str, w: int, d: int, e: int):
    """Atualiza cache com resultado da última sessão."""
    cache = load_arena_cache()
    cache["last_elo"] = elo
    cache["last_league"] = league
    cache["last_w"] = w
    cache["last_d"] = d
    cache["last_e"] = e
    save_arena_cache(cache)
