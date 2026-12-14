"""
Módulo de Automação das Ruínas (Masmorras) do Baiak Idle.

O menu "Ruínas" fica dentro do menu de teleporte (botão "Ruínas", data-tp="masmorras")
e abre o modal #masmorras-modal contendo um único card (.im-card.ms-card) com:

  - Abas de grau: .set-navitem.ms-aba  -> "Fácil" | "Médio" | "Difícil"
  - Cards das masmorras: .ms-card2[data-id="masmorra-N"] (e variantes "Nb")
        .ms-ban-nm            nome da ruína
        .ms-ban-tags .ms-chip status ("Degrau limpo", "Próxima")
        .ms-chefe span[title] chefe da ruína
        .ms-req               requisito ("Nível 400+" ou "Limpe a anterior")
        .ms-pity-top b        garantia no formato "10/36"
        .ms-pity[data-tip]    explicação da garantia
        .ms-drops .ms-slot    itens do pool de loot
        .ms-enter-card        botão "Entrar"
        classes do card: (nenhuma) | "prox" | "locked" | botão com "travado"
  - Cabeçalho de energia: .ms-en-big e .ms-en-sub
  - Rodapé: .ms-saldo (energia atual), .ms-rolls-b (1x / 2x), .im-closebtn.ms-fechar-pe

Energia: compartilhada (máximo 720, regenera 10 por hora). O custo por run é lido
do próprio jogo em .ms-rolls small ("40 de energia · 1 rolagem" / "80 de energia ·
2 rolagens · conta 2 na garantia"), sem hardcode.
"""

import asyncio
import json
import re

from baiaidle.settings import get_setting, set_setting
from baiaidle.guild import ensure_hunt_menus_closed


RUINAS_TIERS = {"facil": "Fácil", "medio": "Médio", "dificil": "Difícil"}

RUINAS_TIERS_POR_TIER = 3  # tier 1-3 -> Fácil, 4-6 -> Médio, 7-9 -> Difícil

# Motivos de recusa enviados pelo jogo (tabela interna do cliente).
RUINAS_ERROS = {
    "closed": "As Ruínas estão desligadas agora.",
    "unknown": "Ruína desconhecida.",
    "locked": "Limpe o degrau anterior primeiro.",
    "no_energy": "Sem energia e sem runs sem prêmio nesta semana.",
    "in_boss": "Saia do boss antes de entrar na ruína.",
    "in_dungeon": "Saia da Dungeon antes de entrar na ruína.",
    "in_expedition": "Você já está numa expedição ou ruína.",
    "pity_pending": "Escolha o item garantido antes de entrar.",
    "too_fast": "Espere alguns segundos para entrar de novo.",
    "create_failed": "Não deu para abrir a ruína agora. Tente de novo.",
    "level": "Nível insuficiente para entrar.",
}


def log_ruinas(msg: str):
    print(f"[Ruínas] {msg}")


def extract_execute_result(result):
    """Extrai o valor retornado pelo execute_script() do Pydoll."""
    try:
        return result["result"]["result"].get("value")
    except (TypeError, KeyError, AttributeError):
        return result


def parse_json_result(result):
    """Converte o resultado de execute_script em dicionário/lista Python."""
    value = extract_execute_result(result)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


def normalize_ruinas_tier(value) -> str:
    """Normaliza 'Fácil', 'dificil', 7, 4 etc. para 'facil' | 'medio' | 'dificil'."""
    if value is None:
        return "facil"
    if isinstance(value, int):
        idx = max(0, min(RUINAS_TIERS_POR_TIER - 1, (value - 1) // RUINAS_TIERS_POR_TIER))
        return ("facil", "medio", "dificil")[idx]
    txt = str(value).strip().lower()
    txt = (txt.replace("á", "a").replace("é", "e").replace("í", "i")
              .replace("õ", "o").replace("ú", "u"))
    if txt.startswith("dific"):
        return "dificil"
    if txt.startswith("medi"):
        return "medio"
    return "facil"


def ruinas_tier_label(tier: str) -> str:
    return RUINAS_TIERS.get(normalize_ruinas_tier(tier), "Fácil")


def ruinas_tier_from_level(min_level) -> str:
    """Estimativa do grau a partir do nível mínimo (apenas informativo)."""
    try:
        lvl = int(min_level)
    except (TypeError, ValueError):
        return "facil"
    if lvl <= 200:
        return "facil"
    if lvl <= 350:
        return "medio"
    return "dificil"


def parse_frac(text: str) -> tuple[int | None, int | None]:
    """Extrai (atual, máximo) de textos como '10/36' ou '2 / 36'."""
    if not text:
        return None, None
    m = re.search(r"(\d+)\s*/\s*(\d+)", text)
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2))


def parse_ruinas_cost(text: str) -> int | None:
    """Extrai o custo em energia de '40 de energia · 1 rolagem'."""
    if not text:
        return None
    m = re.search(r"(\d+)\s*de\s*energia", text, re.IGNORECASE)
    return int(m.group(1)) if m else None


def parse_ruinas_level_req(text: str) -> int | None:
    """Extrai 400 de 'Nível 400+'."""
    if not text:
        return None
    m = re.search(r"n[ií]vel\s*(\d+)", text, re.IGNORECASE)
    return int(m.group(1)) if m else None


def format_pity_bar(cur: int | None, maxv: int | None, width: int = 10) -> str:
    """Barra textual para a tela do Telegram (ex.: [███░░░░░░░] 28%)."""
    if not cur or not maxv or maxv <= 0:
        filled, pct = 0, 0
    else:
        ratio = max(0.0, min(1.0, cur / maxv))
        filled = int(round(ratio * width))
        pct = int(round(ratio * 100))
    return f"[{'█' * filled}{'░' * (width - filled)}] {pct}%"


# ============================================================
# NAVEGAÇÃO
# ============================================================

async def ruinas_modal_visible(tab) -> bool:
    """Verifica se o modal das Ruínas está aberto."""
    res = await tab.execute_script("""
    (() => {
        const m = document.getElementById('masmorras-modal');
        if (!m || m.classList.contains('hidden')) return false;
        return !!m.querySelector('.im-card.ms-card');
    })()
    """)
    return bool(extract_execute_result(res))


async def open_ruinas_menu(tab, timeout: float = 8.0) -> bool:
    """
    Abre o menu de teleporte e entra em Ruínas (#masmorras-modal).
    Já retorna com o modal aberto e o card renderizado.
    """
    log_ruinas("Abrindo Teleporte > Ruínas...")
    await ensure_hunt_menus_closed(tab)

    if await ruinas_modal_visible(tab):
        return True

    res = await tab.execute_script("""
    (() => {
        const btn = document.querySelector('#teleport-menu button[data-tp="masmorras"]');
        if (btn) { btn.click(); return JSON.stringify({clicked: "masmorras"}); }
        const wave = document.getElementById('wave-title');
        if (wave) wave.click();
        return JSON.stringify({clicked: "teleport"});
    })()
    """)
    info = parse_json_result(res) or {}

    if info.get("clicked") != "masmorras":
        # Menu de teleportes acabou de abrir: tenta o botão de novo.
        await asyncio.sleep(0.6)
        await tab.execute_script("""
        (() => { const b = document.querySelector('#teleport-menu button[data-tp="masmorras"]'); if (b) b.click(); return !!b; })()
        """)

    start = asyncio.get_running_loop().time()
    while (asyncio.get_running_loop().time() - start) < timeout:
        if await ruinas_modal_visible(tab):
            await asyncio.sleep(0.3)
            return True
        await asyncio.sleep(0.25)

    log_ruinas("Aviso: modal das Ruínas não abriu a tempo.")
    return False


async def close_ruinas_modal(tab):
    """Fecha o modal das Ruínas e limpa menus residuais."""
    await tab.execute_script("""
    (() => {
        const b = document.querySelector('#masmorras-modal .im-closebtn.ms-fechar-pe');
        if (b) b.click();
        const m = document.getElementById('masmorras-modal');
        if (m) m.classList.add('hidden');
        return true;
    })()
    """)
    await asyncio.sleep(0.3)
    await ensure_hunt_menus_closed(tab)


async def switch_ruinas_tier(tab, tier: str) -> bool:
    """Seleciona a aba Fácil/Médio/Difícil dentro do card das Ruínas."""
    label = json.dumps(ruinas_tier_label(tier))
    res = await tab.execute_script(f"""
    (() => {{
        const btns = Array.from(document.querySelectorAll('#masmorras-modal .set-navitem.ms-aba'));
        const b = btns.find(x => x.innerText.trim() === {label});
        if (b) {{ b.click(); return true; }}
        return false;
    }})()
    """)
    await asyncio.sleep(0.6)
    return bool(extract_execute_result(res))


# ============================================================
# LEITURA
# ============================================================

_READ_OVERVIEW_JS = """
(() => {
    const card = document.querySelector('#masmorras-modal .im-card.ms-card');
    if (!card) return JSON.stringify({ok: false, reason: 'no_card'});
    const t = (sel) => { const e = card.querySelector(sel); return e ? e.innerText.trim() : ''; };
    const aba = Array.from(card.querySelectorAll('.set-navitem.ms-aba'))
        .map(b => ({label: b.innerText.trim(), on: b.classList.contains('on')}));
    const chars = Array.from(card.querySelectorAll('.exp-pick .bar-char'))
        .map(b => ({sigla: b.innerText.trim(), nome: b.getAttribute('title') || '', ativo: b.classList.contains('active')}));
    return JSON.stringify({
        ok: true,
        premio_big: t('.ms-en-big'),
        energia_sub: t('.ms-en-sub'),
        energia_saldo: t('.ms-saldo b'),
        rolls_info: t('.ms-rolls small'),
        rolls: Array.from(card.querySelectorAll('.ms-rolls-b'))
            .map(b => ({label: b.innerText.trim(), on: b.classList.contains('on')})),
        abas: aba,
        personagem: t('.exp-pick-who'),
        personagens: chars,
        erro: (() => { const e = card.querySelector('.ms-err:not(.hidden)'); return e ? e.innerText.trim() : ''; })(),
    });
})()
"""


async def read_ruinas_overview(tab) -> dict | None:
    """
    Lê o estado geral das Ruínas: energia, runs com prêmio, multiplicador atual,
    abas disponíveis e personagem selecionado.
    """
    data = parse_json_result(await tab.execute_script(_READ_OVERVIEW_JS))
    if not isinstance(data, dict) or not data.get("ok"):
        return None

    cur, mx = parse_frac(data.get("energia_saldo") or data.get("energia_sub") or "")
    data["energia_atual"] = cur
    data["energia_max"] = mx
    data["custo_atual"] = parse_ruinas_cost(data.get("rolls_info"))
    data["mult_atual"] = 2 if any(r.get("on") and r.get("label") == "2x" for r in data.get("rolls", [])) else 1
    return data


_READ_CARDS_JS = """
(() => {
    const grid = document.querySelector('#masmorras-modal .ms-grid3');
    if (!grid) return JSON.stringify({ok: false, reason: 'no_grid'});
    const cards = Array.from(grid.querySelectorAll('.ms-card2')).map(c => {
        const q = (sel) => { const e = c.querySelector(sel); return e ? e : null; };
        const txt = (sel) => { const e = q(sel); return e ? e.innerText.trim() : ''; };
        const pityTxt = txt('.ms-pity-top b');
        const btn = q('.ms-enter-card');
        const chipEls = Array.from(c.querySelectorAll('.ms-ban-tags .ms-chip'));
        return {
            id: c.getAttribute('data-id') || '',
            nome: txt('.ms-ban-nm'),
            status_chips: chipEls.map(ch => ({cls: ch.className, texto: ch.innerText.trim()})),
            chefe: (q('.ms-chefe span') || {}).title || txt('.ms-chefe'),
            req_txt: txt('.ms-req'),
            req_tip: (q('.ms-req') || {}).getAttribute('data-tip') || '',
            pity_txt: pityTxt,
            pity_tip: (q('.ms-pity') || {}).getAttribute('data-tip') || '',
            drops: Array.from(c.querySelectorAll('.ms-drops .ms-slot')).map(s => ({
                item: ((s.querySelector('img') || {}).alt || '').trim(),
                tip: s.getAttribute('data-tip') || '',
            })),
            btn_txt: btn ? btn.innerText.trim() : '',
            btn_disabled: btn ? !!btn.disabled : null,
            btn_travado: btn ? btn.classList.contains('travado') : false,
            is_prox: c.classList.contains('prox'),
            is_locked: c.classList.contains('locked'),
        };
    });
    return JSON.stringify({ok: true, cards});
})()
"""


def _decorate_ruinas_card(raw: dict) -> dict:
    """Normaliza um card cru do DOM para o formato usado pelo Telegram."""
    pity_cur, pity_max = parse_frac(raw.get("pity_txt"))
    faltam = (pity_max - pity_cur) if (pity_cur is not None and pity_max) else None
    level_req = parse_ruinas_level_req(raw.get("req_txt"))

    if raw.get("is_locked"):
        status = "locked"
    elif raw.get("btn_travado"):
        status = "pity_pending"
    elif raw.get("btn_txt"):
        status = "próxima" if raw.get("is_prox") else "available"
    else:
        status = "locked"

    chip_texts = " ".join(c.get("texto", "") for c in raw.get("status_chips", []))
    if "Degrau limpo" in chip_texts and status in ("available", "próxima"):
        status += " (degrau limpo)"

    return {
        "id": raw.get("id", ""),
        "nome": raw.get("nome", ""),
        "chefe": (raw.get("chefe") or "").replace("Chefe ", "").strip(),
        "nivel_minimo": level_req,
        "grau": ruinas_tier_from_level(level_req),
        "pity_atual": pity_cur,
        "pity_max": pity_max,
        "pity_faltam": faltam,
        "pity_txt": raw.get("pity_txt", ""),
        "pity_tip": raw.get("pity_tip", ""),
        "status": status,
        "is_available": bool(raw.get("btn_txt")) and not raw.get("btn_disabled") and not raw.get("btn_travado"),
        "is_prox": bool(raw.get("is_prox")),
        "is_locked": bool(raw.get("is_locked")),
        "btn_txt": raw.get("btn_txt", ""),
        "btn_disabled": raw.get("btn_disabled"),
        "req_txt": raw.get("req_txt", ""),
        "req_tip": raw.get("req_tip", ""),
        "drops": raw.get("drops", []),
    }


async def read_ruinas_cards(tab, tier: str | None = None) -> list[dict]:
    """
    Lê os cards de masmorra atualmente renderizados. Se `tier` for informado,
    troca para a aba correspondente antes de ler.
    """
    if tier:
        await switch_ruinas_tier(tab, tier)

    data = parse_json_result(await tab.execute_script(_READ_CARDS_JS))
    if not isinstance(data, dict) or not data.get("ok"):
        return []
    return [_decorate_ruinas_card(c) for c in data.get("cards", [])]


async def read_ruinas_all(tab) -> dict:
    """Lê as três abas e devolve {overview, tiers: {facil: [...], medio: [...], dificil: [...]}}."""
    overview = await read_ruinas_overview(tab) or {}
    tiers = {}
    for tier in ("facil", "medio", "dificil"):
        tiers[tier] = await read_ruinas_cards(tab, tier)
    # Devolve a aba original para a última usada.
    saved = normalize_ruinas_tier(get_setting("ruinas_last_tier", "dificil"))
    if saved in tiers:
        await switch_ruinas_tier(tab, saved)
    return {"overview": overview, "tiers": tiers}


# ============================================================
# MULTIPLICADOR
# ============================================================

async def set_ruinas_multiplier(tab, mult: int) -> dict | None:
    """
    Seleciona o multiplicador de prêmios (1x ou 2x) no rodapé das Ruínas.
    Retorna o overview atualizado com `mult_atual` e `custo_atual`.
    """
    target = "2x" if int(mult) >= 2 else "1x"
    res = await tab.execute_script(f"""
    (() => {{
        const btns = Array.from(document.querySelectorAll('#masmorras-modal .ms-rolls-b'));
        const b = btns.find(x => x.innerText.trim() === '{target}');
        if (!b) return false;
        if (!b.classList.contains('on')) b.click();
        return true;
    }})()
    """)
    if not extract_execute_result(res):
        log_ruinas(f"Aviso: botão de multiplicador {target} não encontrado.")
        return None

    await asyncio.sleep(0.6)
    set_setting("ruinas_multiplier", 2 if target == "2x" else 1)
    return await read_ruinas_overview(tab)


# ============================================================
# ENTRAR NA RUÍNA
# ============================================================

async def enter_ruina(tab, masmorra_id: str, mult: int | None = None) -> tuple[bool, str]:
    """
    Entra numa ruína específica.
    `masmorra_id` é o data-id do card (ex.: 'masmorra-4b') ou parte dele ('4b').
    Retorna (sucesso, mensagem).
    """
    target = masmorra_id if str(masmorra_id).startswith("masmorra-") else f"masmorra-{masmorra_id}"

    overview = await read_ruinas_overview(tab) or {}
    if mult in (1, 2):
        novo = await set_ruinas_multiplier(tab, mult)
        if novo:
            overview = novo

    # Verifica se o jogador está numa localização válida (não em Casa/cidade)
    location_check = await tab.execute_script("""
    (() => {
        const wave = document.getElementById('wave-title');
        const waveText = wave ? wave.innerText.trim() : '';
        const isCasa = waveText === 'Casa' || waveText.includes('Casa');
        const isCity = waveText === 'Cidade' || waveText.includes('Cidade');
        return JSON.stringify({wave: waveText, isCasa, isCity, invalid: isCasa || isCity});
    })()
    """)
    loc_data = parse_json_result(location_check)
    if loc_data and loc_data.get("invalid"):
        wave = loc_data.get("wave", "desconhecida")
        msg = f"Não é possível entrar na Ruína a partir de '{wave}'. Vá para uma hunt primeiro."
        log_ruinas(msg)
        return False, msg

    res = await tab.execute_script(f"""
    (() => {{
        const card = document.querySelector('#masmorras-modal .ms-card2[data-id="{target}"]');
        if (!card) return JSON.stringify({{ok: false, reason: 'unknown', nome: ''}});
        if (card.classList.contains('locked')) return JSON.stringify({{ok: false, reason: 'locked', nome: (card.querySelector('.ms-ban-nm') || {{}}).innerText || ''}});
        const btn = card.querySelector('.ms-enter-card');
        if (!btn) return JSON.stringify({{ok: false, reason: 'locked', nome: (card.querySelector('.ms-ban-nm') || {{}}).innerText || ''}});
        if (btn.classList.contains('travado')) return JSON.stringify({{ok: false, reason: 'pity_pending', nome: (card.querySelector('.ms-ban-nm') || {{}}).innerText || ''}});
        if (btn.disabled) return JSON.stringify({{ok: false, reason: 'disabled', nome: (card.querySelector('.ms-ban-nm') || {{}}).innerText || ''}});
        const nome = (card.querySelector('.ms-ban-nm') || {{}}).innerText || '';
        const pity = (card.querySelector('.ms-pity-top b') || {{}}).innerText || '';
        btn.click();
        return JSON.stringify({{ok: true, nome: nome.trim(), pity: pity.trim(), btn: btn.innerText.trim()}});
    }})()
    """)
    data = parse_json_result(res)
    if not isinstance(data, dict) or not data.get("ok"):
        reason = (data or {}).get("reason", "unknown")
        msg = RUINAS_ERROS.get(reason, f"Não foi possível entrar na ruína ({reason}).")
        log_ruinas(f"Falha ao entrar em {target}: {reason}")
        return False, msg

    # Verifica se o teleporte realmente aconteceu (modal fechou ou wave mudou)
    await asyncio.sleep(1.5)
    teleport_check = await tab.execute_script("""
    (() => {
        const modal = document.getElementById('masmorras-modal');
        const modalHidden = !modal || modal.classList.contains('hidden') || modal.offsetParent === null;
        const wave = document.getElementById('wave-title');
        const waveText = wave ? wave.innerText.trim() : '';
        return JSON.stringify({modalHidden, wave: waveText, teleported: modalHidden && waveText !== 'Casa'});
    })()
    """)
    tp_data = parse_json_result(teleport_check)
    if not tp_data or not tp_data.get("teleported"):
        wave = tp_data.get("wave", "desconhecida")
        modal_open = not tp_data.get('modalHidden')
        log_ruinas(f"Teleporte para Ruína falhou - ainda em '{wave}', modal aberto: {modal_open}")
        return False, f"Teleporte para a Ruína não ocorreu (ainda em '{wave}'). Verifique se você está numa hunt válida."

    nome = data.get("nome", masmorra_id)
    mult_txt = "2x" if (overview.get("mult_atual") == 2) else "1x"
    log_ruinas(f"Entrando em {nome} ({mult_txt})...")
    return True, nome


# ============================================================
# CACHE DE PROGRESSO (pity / runs)
# ============================================================

RUINAS_CACHE_KEY = "ruinas_progress"


def load_ruinas_cache() -> dict:
    """Histórico local por masmorra: {id: {runs, pity_atual, pity_max, nome, chefe, nivel_minimo, last_run_at}}."""
    data = get_setting(RUINAS_CACHE_KEY, {})
    return data if isinstance(data, dict) else {}


def record_ruinas_read(cards_by_tier: dict) -> dict:
    """Grava no cache o estado lido do jogo (fonte da verdade é o jogo)."""
    cache = load_ruinas_cache()
    for cards in (cards_by_tier or {}).values():
        for c in cards:
            if not c.get("id"):
                continue
            cache[c["id"]] = {
                "nome": c.get("nome"),
                "chefe": c.get("chefe"),
                "nivel_minimo": c.get("nivel_minimo"),
                "pity_atual": c.get("pity_atual"),
                "pity_max": c.get("pity_max"),
                "runs": cache.get(c["id"], {}).get("runs", 0),
                "last_read_at": cache.get(c["id"], {}).get("last_read_at"),
            }
    set_setting(RUINAS_CACHE_KEY, cache)
    return cache


def record_ruinas_run(masmorra_id: str) -> dict:
    """Incrementa o contador local de runs feitas pelo bot numa masmorra."""
    cache = load_ruinas_cache()
    entry = cache.get(masmorra_id, {})
    entry["runs"] = int(entry.get("runs", 0)) + 1
    entry["last_run_at"] = asyncio.get_running_loop().time()
    cache[masmorra_id] = entry
    set_setting(RUINAS_CACHE_KEY, cache)
    return cache


def parse_ruinas_callback(data: str, prefix: str) -> tuple[str, str]:
    """
    Extrai (masmorra_id, tier) de callbacks como
    'ruinas_card_masmorra-4b', 'ruinas_enter_masmorra-4b_dificil'.
    Os data-id do jogo usam hífen ('masmorra-4b'), então o único underline
    separador é o que precede o tier.
    """
    resto = data[len(prefix):] if data.startswith(prefix) else data
    if not resto:
        return "", "dificil"
    head, _, tail = resto.rpartition("_")
    candidato_tier = normalize_ruinas_tier(tail)
    if tail and candidato_tier == tail:
        return head, candidato_tier
    return resto, "dificil"


def recommend_ruinas_card(cards: list[dict]) -> dict | None:
    """
    Sugere a masmorra mais próxima de garantir o item (menor `pity_faltam`),
    ignorando as bloqueadas. Desempate: maior pity_max (recompensa melhor).
    """
    ok = [c for c in cards if c.get("is_available")]
    if not ok:
        return None

    def key(c):
        faltam = c.get("pity_faltam")
        return (
            faltam if faltam is not None else 10 ** 9,
            -(c.get("pity_max") or 0),
        )

    return sorted(ok, key=key)[0]


# ============================================================
# MONITORAMENTO DA RUN
# ============================================================

_REWARD_MODAL_ID = "masmorra-reward-modal"

_READ_RUN_JS = f"""
(() => {{
    const reward = document.getElementById('{_REWARD_MODAL_ID}');
    const rewardVisible = !!reward && !reward.classList.contains('hidden') && reward.offsetParent !== null;
    const nomeEl = reward ? reward.querySelector('.ms-bau-nome') : null;
    const wave = document.getElementById('wave-title');
    const saldo = document.querySelector('#masmorras-modal .ms-saldo b');
    const err = document.querySelector('#masmorras-modal .ms-err:not(.hidden)');
    return JSON.stringify({{
        reward_visible: rewardVisible,
        reward_tipo: nomeEl ? (nomeEl.querySelector('small') || {{}}).innerText || '' : '',
        reward_nome: nomeEl ? (nomeEl.querySelector('b') || {{}}).innerText || '' : '',
        wave: wave ? wave.innerText.trim() : '',
        energia: saldo ? saldo.innerText.trim() : '',
        erro: err ? err.innerText.trim() : '',
    }});
}})()
"""


async def get_ruinas_reward(tab) -> dict | None:
    """
    Lê o modal de recompensa da ruína (#masmorra-reward-modal).
    Retorna None quando não há recompensa exibida.
    """
    data = parse_json_result(await tab.execute_script(_READ_RUN_JS))
    if not isinstance(data, dict) or not data.get("reward_visible"):
        return None
    tipo = (data.get("reward_tipo") or "").strip()
    return {
        "tipo": tipo,
        "nome": (data.get("reward_nome") or "").strip(),
        "garantido": "garantid" in tipo.lower(),
        "em_dobro": "dobro" in tipo.lower(),
    }


async def close_ruinas_reward(tab):
    """Fecha o modal de recompensa da ruína, se ainda estiver aberto."""
    await tab.execute_script(f"""
    (() => {{
        const m = document.getElementById('{_REWARD_MODAL_ID}');
        if (!m) return false;
        const btn = m.querySelector('button, .im-closebtn');
        if (btn) btn.click();
        m.classList.add('hidden');
        return true;
    }})()
    """)
    await asyncio.sleep(0.3)


async def monitor_ruina_run(
    tab,
    nome: str,
    on_message=None,
    timeout_min: float = 20.0,
    poll_s: float = 5.0,
) -> dict:
    """
    Acompanha a run da ruína até o modal de recompensa aparecer, a energia cair
    ou o tempo limite passar. Não controla o combate: apenas observa e notifica.

    Retorna {"concluida": bool, "garantido": bool, "recompensa": dict|None, "motivo": str}.
    """
    limite = timeout_min * 60.0
    start = asyncio.get_running_loop().time()
    energia_inicial = None
    ultimo_avisado = None
    resultado = {"concluida": False, "garantido": False, "recompensa": None, "motivo": "timeout"}

    while (asyncio.get_running_loop().time() - start) < limite:
        data = parse_json_result(await tab.execute_script(_READ_RUN_JS)) or {}

        if data.get("erro"):
            resultado["motivo"] = data["erro"]
            break

        if data.get("reward_visible"):
            reward = await get_ruinas_reward(tab) or {}
            resultado["concluida"] = True
            resultado["recompensa"] = reward
            resultado["garantido"] = bool(reward.get("garantido"))
            resultado["motivo"] = "recompensa"
            await close_ruinas_reward(tab)
            break

        # Sinal alternativo: a energia das ruínas caiu -> a run começou/terminou.
        cur, _ = parse_frac(data.get("energia", ""))
        if cur is not None:
            if energia_inicial is None:
                energia_inicial = cur
            elif cur < energia_inicial:
                resultado["concluida"] = True
                resultado["motivo"] = "energia_consumida"
                break

        wave = (data.get("wave") or "").strip()
        if wave and wave != ultimo_avisado:
            ultimo_avisado = wave
            if on_message:
                await on_message(f"🏛️ *Ruínas em andamento:* {wave}")

        await asyncio.sleep(poll_s)

    if on_message:
        decorrido = int(asyncio.get_running_loop().time() - start)
        if resultado["concluida"]:
            recompensa = resultado.get("recompensa") or {}
            extra = ""
            if recompensa.get("nome"):
                extra = f"\n📦 Recompensa: *{recompensa['nome']}*"
            if resultado.get("garantido"):
                extra += "\n⭐ *Item garantido atingido!*"
            await on_message(
                f"✅ *Ruína concluída:* {nome}\n"
                f"⏱️ Duração: {decorrido // 60}min {decorrido % 60}s{extra}"
            )
        else:
            await on_message(
                f"⚠️ *Run de {nome} sem confirmação de conclusão* "
                f"({resultado['motivo']}, {decorrido // 60}min)."
            )

    return resultado

