import asyncio
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from baiaidle.config import TWITCH_OAUTH_TOKEN, TWITCH_CHANNEL  # noqa: F401  (reexport)

# ============================================================
# TWITCH CHAT (recompensa de Streaming Coin)
# ============================================================
# Estratégia:
#   - A lista de lives válidas é lida do próprio modal "Twitch" do jogo
#     (aba "Ao vivo"). Cada tile traz o login do canal na URL da thumbnail
#     (live_user_<login>-<w>x<h>.jpg).
#   - O chat é conectado por IRC autenticado com o token OAuth. O NICK
#     precisa ser o login da Twitch vinculada (validado via
#     https://id.twitch.tv/oauth2/validate). Conexões anônimas
#     (justinfan*) NÃO aparecem na lista de chatters e não contam.
# ============================================================

TWITCH_IRC_HOST = "irc.chat.twitch.tv"
TWITCH_IRC_PORT = 6697
TWITCH_VALIDATE_URL = "https://id.twitch.tv/oauth2/validate"

# Referências da thread do chat
_chat_thread = None
_chat_stop_event = None
_chat_socket = None
_current_channel = None
_current_nick = None
_current_token = None
_last_error = ""


# ============================================================
# HELPERS
# ============================================================

def extract_execute_result(result):
    """Normaliza o retorno de tab.execute_script (Pydoll)."""
    try:
        return result["result"]["result"].get("value")
    except (TypeError, KeyError, AttributeError):
        return result


def normalize_token(token: str) -> str:
    """Remove o prefixo oauth: (o IRC exige, a API não)."""
    token = (token or "").strip()
    if token.lower().startswith("oauth:"):
        return token[6:].strip()
    return token


_PREVIEW_RE = re.compile(r"live_user_([^/?#&]+?)-\d+x\d+", re.IGNORECASE)
_PREVIEW_FALLBACK_RE = re.compile(r"live_user_([^/?#&]+)", re.IGNORECASE)


def extract_login_from_preview(src: str) -> str | None:
    """
    Extrai o login do canal a partir da URL da thumbnail:
    https://static-cdn.jtvnw.net/previews-ttv/live_user_<login>-320x180.jpg
    """
    if not src:
        return None
    match = _PREVIEW_RE.search(src) or _PREVIEW_FALLBACK_RE.search(src)
    if not match:
        return None
    login = urllib.parse.unquote(match.group(1)).strip().lower()
    return login or None


def pick_live(lives: list, exclude: str | None = None) -> dict | None:
    """
    Escolhe a melhor live da lista lida do jogo.

    Regras:
      - Precisa ter login.
      - Descarta lives com drop encerrado hoje (off) — não rendem nada.
      - Descarta `exclude` (login atual), quando informado.
      - Prefere lives não-AFK (o bônus diário não vale em AFK).
      - Mantém a ordem do jogo (parceiros oficiais primeiro).
    """
    blocked = (exclude or "").strip().lower()
    candidates = [
        live for live in (lives or [])
        if live.get("login")
        and not live.get("off")
        and live.get("login", "").lower() != blocked
    ]
    if not candidates:
        return None

    active = [live for live in candidates if not live.get("afk")]
    pool = active or candidates
    return pool[0]


def validate_token(token: str) -> tuple[bool, str]:
    """
    Valida o token na Twitch e devolve o login da conta.
    Retorna (True, login) ou (False, mensagem_de_erro).
    """
    raw = normalize_token(token)
    if not raw:
        return False, "Token da Twitch vazio."

    request = urllib.request.Request(
        TWITCH_VALIDATE_URL,
        headers={"Authorization": f"OAuth {raw}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return False, "Token inválido ou expirado. Gere outro no twitchtokengenerator.com."
        return False, f"Twitch recusou a validação (HTTP {exc.code})."
    except Exception as exc:  # rede, DNS, timeout...
        return False, f"Falha ao validar o token: {exc}"

    login = str(data.get("login") or "").strip()
    if not login:
        return False, "Token válido, mas a Twitch não devolveu o login da conta."
    return True, login


# ============================================================
# LEITURA DO MODAL DO JOGO
# ============================================================

_JS_OPEN_MODAL = """
(() => {
    const orb = document.getElementById('twitch-orb');
    if (!orb || orb.classList.contains('hidden')) return false;
    orb.click();
    return true;
})()
"""

_JS_MODAL_VISIBLE = """
(() => {
    const modal = document.getElementById('twitch-modal');
    return !!modal && !modal.classList.contains('hidden');
})()
"""

_JS_READ_LIVES = """
(() => {
    const modal = document.getElementById('twitch-modal');
    if (!modal || modal.classList.contains('hidden')) {
        return JSON.stringify({ found: false, lives: [] });
    }

    // Abre a aba "Ao vivo" (data-tab="live").
    const liveTab = modal.querySelector('#twitch-tabs [data-tab="live"]');
    if (liveTab) liveTab.click();

    // Garante a subtaba "No ar" (a primeira). AFK fica na segunda.
    const activeSub = modal.querySelector('.tw-subtabs .tw-subtab');
    if (activeSub) activeSub.click();

    const lives = [];
    const seen = new Set();

    for (const tile of modal.querySelectorAll('.tw-tile')) {
        const img = tile.querySelector('img.tw-thumb-img');
        const src = img ? (img.getAttribute('src') || '') : '';
        const match = src.match(/live_user_([^-\\/]+)-\\d+x\\d+/i) ||
                      src.match(/live_user_([^\\/?#&]+)/i);
        if (!match) continue;

        const login = decodeURIComponent(match[1]).trim().toLowerCase();
        if (!login || seen.has(login)) continue;
        seen.add(login);

        const metaEl = (tile.nextElementSibling &&
                        tile.nextElementSibling.classList.contains('tw-tile-meta'))
            ? tile.nextElementSibling : null;

        lives.push({
            login: login,
            name: ((tile.querySelector('.tw-tile-name') || {}).textContent || '').trim(),
            title: ((tile.querySelector('.tw-tile-title') || {}).textContent || '').trim(),
            off: tile.classList.contains('off'),
            afk: !!tile.querySelector('.twl-pill-afk'),
            partner: !!tile.querySelector('.tw-partner'),
            meta: metaEl ? (metaEl.textContent || '').trim() : ''
        });
    }

    return JSON.stringify({ found: true, lives: lives });
})()
"""

_JS_CLOSE_MODAL = """
(() => {
    const btn = document.getElementById('twitch-modal-close');
    if (btn) btn.click();
})()
"""

_JS_READ_STATUS = """
(() => {
    const modal = document.getElementById('twitch-modal');
    if (!modal || modal.classList.contains('hidden')) {
        return JSON.stringify({ found: false });
    }

    // Abre a aba "Hoje", onde fica o quadro "Sua contagem agora".
    const todayTab = modal.querySelector('#twitch-tabs [data-tab="hoje"]');
    if (todayTab) todayTab.click();

    const result = { found: false };

    const pres = modal.querySelector('section.tw-pres');
    if (pres) {
        const stateClass = Array.from(pres.classList).find(c => c.startsWith('is-')) || '';
        result.found = true;
        result.state = stateClass ? stateClass.slice(3) : 'unknown';
        const chip = pres.querySelector('.tw-pres-chip');
        result.label = chip ? (chip.textContent || '').trim() : '';
        const big = pres.querySelector('.tw-big');
        result.big = big ? (big.textContent || '').trim() : '';
        result.notes = Array.from(pres.querySelectorAll('p.tw-note'))
            .map(p => (p.textContent || '').trim())
            .filter(Boolean);
    }

    // Quadro "Assistindo hoje".
    for (const sec of modal.querySelectorAll('section.tw-sec')) {
        const heading = sec.querySelector('.tw-sec-h > span');
        if (heading && (heading.textContent || '').trim() === 'Assistindo hoje') {
            const big = sec.querySelector('.tw-big');
            const aside = sec.querySelector('.tw-sec-aside');
            result.today_big = big ? (big.textContent || '').trim() : '';
            result.today_aside = aside ? (aside.textContent || '').trim() : '';
            break;
        }
    }

    // Conta vinculada.
    const who = modal.querySelector('.tw-link-who');
    if (who) {
        const name = who.querySelector('b');
        result.linked_name = name ? (name.textContent || '').trim() : '';
        const login = Array.from(who.querySelectorAll('span.muted'))
            .map(s => (s.textContent || '').trim())
            .find(t => t.startsWith('@'));
        result.linked_login = login ? login.slice(1) : '';
    }

    return JSON.stringify(result);
})()
"""

_JS_READ_SHOP = """
(() => {
    const modal = document.getElementById('twitch-modal');
    if (!modal || modal.classList.contains('hidden')) {
        return JSON.stringify({ found: false });
    }

    // Abre a aba "Loja" (data-tab="loja"). Se ja estiver aberta, nao clica de
    // novo: clicar re-renderiza a loja e apaga o aviso da compra.
    const shopTab = modal.querySelector('#twitch-tabs [data-tab="loja"]');
    if (!shopTab) {
        return JSON.stringify({ found: false });
    }
    if (!shopTab.classList.contains('on')) {
        shopTab.click();
    }

    const offers = Array.from(modal.querySelectorAll('.tw-offer')).map(el => {
        const nameEl = el.querySelector('.tw-offer-name b');
        const metaEl = el.querySelector('.tw-offer-name .muted');
        const priceEl = el.querySelector('.tw-offer-price');
        const limitEl = el.querySelector('.tw-offer-lim');
        const buyEl = el.querySelector('.tw-buy');
        const noteEl = el.querySelector('.tw-note');
        return {
            name: nameEl ? (nameEl.textContent || '').trim() : '',
            meta: metaEl ? (metaEl.textContent || '').trim() : '',
            price: priceEl ? (priceEl.textContent || '').replace(/\\s+/g, ' ').trim() : '',
            limit: limitEl ? (limitEl.textContent || '').replace(/\\s+/g, ' ').trim() : '',
            buy: buyEl ? (buyEl.textContent || '').trim() : '',
            buyDisabled: buyEl ? !!buyEl.disabled : null,
            note: noteEl ? (noteEl.textContent || '').replace(/\\s+/g, ' ').trim() : '',
            noteOk: noteEl ? noteEl.classList.contains('ok') : false,
            noteBad: noteEl ? noteEl.classList.contains('bad') : false
        };
    });

    const notes = Array.from(modal.querySelectorAll('.tw-note'))
        .map(n => (n.textContent || '').replace(/\\s+/g, ' ').trim())
        .filter(Boolean);

    const body = modal.querySelector('#twitch-modal-body');
    const bodyText = body ? (body.innerText || '').replace(/\\s+/g, ' ').trim() : '';

    return JSON.stringify({
        found: true,
        balance: ((modal.querySelector('.tw-balance-n') || {}).textContent || '').trim(),
        balanceSub: ((modal.querySelector('.tw-balance-sub') || {}).textContent || '').trim(),
        offers: offers,
        notes: notes,
        empty: bodyText.includes('vazia no momento'),
        loading: bodyText.includes('Carregando') && offers.length === 0
    });
})()
"""


_JS_ARM_PURCHASE = """
(() => {
    const OFFER_NAME = __OFFER_NAME__;
    const EXPECTED_PRICE = __EXPECTED_PRICE__;

    const modal = document.getElementById('twitch-modal');
    if (!modal || modal.classList.contains('hidden')) {
        return JSON.stringify({ ok: false, reason: 'modal' });
    }

    const shopTab = modal.querySelector('#twitch-tabs [data-tab="loja"]');
    if (!shopTab) {
        return JSON.stringify({ ok: false, reason: 'no_tab' });
    }
    if (!shopTab.classList.contains('on')) {
        shopTab.click();
    }

    const findOffer = () => Array.from(modal.querySelectorAll('.tw-offer')).find(el => {
        const name = (el.querySelector('.tw-offer-name b')?.textContent || '').trim();
        return name === OFFER_NAME;
    });

    const offerEl = findOffer();
    if (!offerEl) {
        return JSON.stringify({ ok: false, reason: 'not_found' });
    }

    const price = (offerEl.querySelector('.tw-offer-price')?.textContent || '')
        .replace(/\\s+/g, ' ').trim();
    if (price !== EXPECTED_PRICE) {
        return JSON.stringify({ ok: false, reason: 'price_changed', price: price });
    }

    const buyEl = offerEl.querySelector('.tw-buy');
    if (!buyEl || buyEl.disabled) {
        const notes = Array.from(modal.querySelectorAll('.tw-note')).map(n => (n.innerText || '')
            .replace(/\\s+/g, ' ').trim())
            .filter(t => t && !/carregando/i.test(t));
        return JSON.stringify({
            ok: false,
            reason: 'unavailable',
            buy: buyEl ? (buyEl.textContent || '').trim() : 'sem botao Comprar',
            notes: notes
        });
    }

    const noteEl = offerEl.querySelector('.tw-note');
    const oldNote = noteEl ? (noteEl.textContent || '').replace(/\\s+/g, ' ').trim() : '';
    const oldNoteOk = noteEl ? noteEl.classList.contains('ok') : false;
    const oldNoteBad = noteEl ? noteEl.classList.contains('bad') : false;
    const oldBalance = (modal.querySelector('.tw-balance-n')?.textContent || '').trim();
    const oldLimit = (offerEl.querySelector('.tw-offer-lim')?.textContent || '')
        .replace(/\\s+/g, ' ').trim();

    buyEl.click();

    const confirm = document.getElementById('confirm-modal');
    if (!confirm || confirm.classList.contains('hidden')) {
        return JSON.stringify({ ok: false, reason: 'no_confirm' });
    }

    const body = (document.getElementById('confirm-modal-body')?.innerText || '')
        .replace(/\\s+/g, ' ').trim();
    const yes = document.getElementById('confirm-yes');
    if (!body.includes(OFFER_NAME) || !body.includes(EXPECTED_PRICE) || !yes) {
        document.getElementById('confirm-no')?.click();
        return JSON.stringify({ ok: false, reason: 'mismatch', body: body });
    }

    return JSON.stringify({
        ok: true,
        body: body,
        yesLabel: (yes.textContent || '').trim(),
        oldNote: oldNote,
        oldNoteOk: oldNoteOk,
        oldNoteBad: oldNoteBad,
        oldBalance: oldBalance,
        oldLimit: oldLimit
    });
})()
"""

_JS_CONFIRM_PURCHASE = """
(() => {
    const OFFER_NAME = __OFFER_NAME__;
    const EXPECTED_PRICE = __EXPECTED_PRICE__;

    const confirm = document.getElementById('confirm-modal');
    if (!confirm || confirm.classList.contains('hidden')) {
        return JSON.stringify({ ok: false, reason: 'not_open' });
    }

    const body = (document.getElementById('confirm-modal-body')?.innerText || '')
        .replace(/\\s+/g, ' ').trim();
    const yes = document.getElementById('confirm-yes');
    if (!body.includes(OFFER_NAME) || !body.includes(EXPECTED_PRICE) || !yes) {
        document.getElementById('confirm-no')?.click();
        return JSON.stringify({ ok: false, reason: 'mismatch', body: body });
    }

    yes.click();
    return JSON.stringify({ ok: true, clicked: true });
})()
"""

_JS_CANCEL_PURCHASE = """
(() => {
    const confirm = document.getElementById('confirm-modal');
    if (confirm && !confirm.classList.contains('hidden')) {
        document.getElementById('confirm-no')?.click();
    }
})()
"""

# O aviso do jogo ("Streaming Coins insuficientes.", "Boost se compra numa caçada
# ou na cidade.") some em alguns segundos e some de novo quando a loja re-renderiza.
# Este observador guarda tudo que apareceu em .tw-note e no #log-toasts.
_JS_INSTALL_NOTE_RECORDER = """
(() => {
    const modal = document.getElementById('twitch-modal');
    if (!modal) {
        return JSON.stringify({ installed: false });
    }

    if (!Array.isArray(window.__twNotes)) {
        window.__twNotes = [];

        const seen = new WeakSet();
        const push = (el, kind) => {
            if (!(el instanceof Element) || seen.has(el)) {
                return;
            }
            seen.add(el);
            const text = (el.innerText || el.textContent || '')
                .replace(/\\s+/g, ' ').trim();
            if (!text) {
                return;
            }
            window.__twNotes.push({
                kind: kind,
                text: text,
                ok: el.classList.contains('ok'),
                bad: el.classList.contains('bad'),
                at: Date.now()
            });
            if (window.__twNotes.length > 120) {
                window.__twNotes.shift();
            }
        };

        window.__twNoteObs = new MutationObserver(records => {
            for (const record of records) {
                for (const node of record.addedNodes) {
                    if (!(node instanceof Element)) {
                        continue;
                    }
                    if (node.classList.contains('tw-note')) {
                        push(node, 'note');
                    } else if (node.classList.contains('log-toast')) {
                        push(node, 'log');
                    }
                    if (node.querySelectorAll) {
                        node.querySelectorAll('.tw-note, .log-toast').forEach(el => {
                            push(el, el.classList.contains('tw-note') ? 'note' : 'log');
                        });
                    }
                }
            }
        });

        window.__twNoteObs.observe(modal, { childList: true, subtree: true });

        // O #log-toasts e o #banner-host sao criados/destruidos pelo jogo,
        // entao o observador fica no container #arena.
        const arena = document.getElementById('arena') || document.body;
        window.__twNoteObs.observe(arena, { childList: true, subtree: true });
    }

    return JSON.stringify({ installed: true });
})()
"""

_JS_RESET_NOTE_RECORDER = """
(() => {
    if (Array.isArray(window.__twNotes)) {
        window.__twNotes.length = 0;
    }
    return JSON.stringify({ cleared: Array.isArray(window.__twNotes) });
})()
"""

_JS_READ_NOTES = """
(() => {
    const stored = Array.isArray(window.__twNotes) ? window.__twNotes.slice(-40) : [];
    const live = Array.from(document.querySelectorAll('#twitch-modal .tw-note')).map(el => ({
        kind: 'note',
        text: (el.innerText || '').replace(/\\s+/g, ' ').trim(),
        ok: el.classList.contains('ok'),
        bad: el.classList.contains('bad')
    })).filter(n => n.text);

    return JSON.stringify({ installed: Array.isArray(window.__twNotes), notes: stored, live: live });
})()
"""

_JS_MODAL_STATE = """
(() => {
    const modal = document.getElementById('twitch-modal');
    const confirm = document.getElementById('confirm-modal');
    return JSON.stringify({
        shopOpen: !!modal && !modal.classList.contains('hidden'),
        confirmOpen: !!confirm && !confirm.classList.contains('hidden'),
        confirmText: confirm && !confirm.classList.contains('hidden')
            ? (confirm.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 240)
            : ''
    });
})()
"""


async def open_twitch_modal(tab, timeout: float = 4.0) -> bool:
    """Abre o modal de Twitch do jogo e espera ele ficar visível."""
    if not tab:
        return False

    try:
        opened = extract_execute_result(await tab.execute_script(_JS_OPEN_MODAL))
    except Exception:
        return False
    if not opened:
        return False

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if extract_execute_result(await tab.execute_script(_JS_MODAL_VISIBLE)):
                return True
        except Exception:
            pass
        await asyncio.sleep(0.25)
    return False


async def close_twitch_modal(tab):
    """Fecha o modal de Twitch, se estiver aberto."""
    if not tab:
        return
    try:
        await tab.execute_script(_JS_CLOSE_MODAL)
        await asyncio.sleep(0.3)
    except Exception:
        pass


async def get_twitch_lives(tab, timeout: float = 8.0) -> dict:
    """
    Lê a lista de lives aprovadas do modal de Twitch do jogo.

    A aba "Ao vivo" é preenchida de forma assíncrona (polling do jogo), então
    tentamos algumas vezes até a lista aparecer ou o tempo acabar.

    Retorna {"found": bool, "lives": [{login, name, title, off, afk, partner, meta}]}.
    """
    if not tab:
        return {"found": False, "lives": []}

    if not await open_twitch_modal(tab):
        return {"found": False, "lives": []}

    data = {"found": True, "lives": []}
    deadline = time.monotonic() + timeout
    while True:
        try:
            value = extract_execute_result(await tab.execute_script(_JS_READ_LIVES))
            if isinstance(value, str):
                data = json.loads(value)
            elif isinstance(value, dict):
                data = value
        except Exception:
            data = {"found": False, "lives": []}

        if data.get("lives") or not data.get("found"):
            break
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(1.0)

    await close_twitch_modal(tab)
    return data


async def choose_twitch_live(tab, exclude: str | None = None) -> str | None:
    """Abre o modal do jogo, lê as lives e devolve o login do melhor canal."""
    data = await get_twitch_lives(tab)
    best = pick_live(data.get("lives", []), exclude=exclude)
    return best["login"] if best else None


# ============================================================
# VERIFICADOR DA CONTAGEM ("Sua contagem agora")
# ============================================================

STATE_LABELS = {
    "counting": "Contando",
    "starting": "Começando",
    "bot": "Live fora da contagem",
    "away": "Fora da contagem",
    "never": "Fora da contagem",
}

COUNTING_STATES = ("counting", "starting")
PROBLEM_STATES = ("away", "never", "bot")


async def get_twitch_status(tab, timeout: float = 8.0) -> dict:
    """
    Lê o quadro "Sua contagem agora" da aba "Hoje" do modal da Twitch.

    Retorna:
      {
        found: bool,
        state: "counting"|"starting"|"bot"|"away"|"never"|"unknown",
        label, big, notes,
        today_big, today_aside,
        linked_name, linked_login
      }
    """
    if not tab:
        return {"found": False}

    if not await open_twitch_modal(tab):
        return {"found": False}

    # jAe() dispara um refresh assíncrono do status (W5). Dá um tempo para
    # o dado novo chegar antes de ler o painel.
    await asyncio.sleep(1.2)

    data = {"found": False}
    deadline = time.monotonic() + timeout
    while True:
        try:
            value = extract_execute_result(await tab.execute_script(_JS_READ_STATUS))
            if isinstance(value, str):
                data = json.loads(value)
            elif isinstance(value, dict):
                data = value
        except Exception:
            data = {"found": False}

        if data.get("found"):
            break
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(1.0)

    await close_twitch_modal(tab)
    return data


def status_is_counting(status: dict | None) -> bool:
    return (status or {}).get("state") in COUNTING_STATES


def format_twitch_status(status: dict | None) -> str:
    """Formata o snapshot da contagem para exibir no Telegram."""
    if not status or not status.get("found"):
        return "Contagem: não consegui ler a janela da Twitch no jogo."

    state = status.get("state") or "unknown"
    label = status.get("label") or STATE_LABELS.get(state, state)
    lines = [f"Contagem: {label}"]

    big = (status.get("big") or "").strip()
    if big:
        lines.append(f"Detalhe: {big}")

    notes = [n for n in (status.get("notes") or []) if n]
    if notes:
        lines.append(f"Info: {notes[0]}")

    today = (status.get("today_big") or "").strip()
    aside = (status.get("today_aside") or "").strip()
    if today:
        lines.append(f"Hoje: {today}" + (f" ({aside})" if aside else ""))

    return "\n".join(lines)


def _parse_int_text(text) -> int | None:
    """Extrai um inteiro de textos como '500' ou '1.234'."""
    digits = re.sub(r"\D", "", str(text or ""))
    return int(digits) if digits else None


def parse_shop_balance(text) -> int | None:
    """Saldo da loja como inteiro ('1.234' -> 1234, '' -> None)."""
    return _parse_int_text(text)


def _offer_price_int(offer) -> int | None:
    if not isinstance(offer, dict):
        return None
    return _parse_int_text(offer.get("price"))


def _limit_pairs(limit_text: str) -> list[tuple[int, int]]:
    """Extrai os contadores de limite: 'hoje 1/3', 'total 5/10'."""
    pairs = []
    for used, total in re.findall(r"(\d[\d.]*)\s*/\s*(\d[\d.]*)", str(limit_text or "")):
        used_n = _parse_int_text(used)
        total_n = _parse_int_text(total)
        if used_n is not None and total_n is not None:
            pairs.append((used_n, total_n))
    return pairs


def offer_purchase_state(offer: dict, balance: int | None) -> dict:
    """
    Decide se a oferta pode ser comprada agora, com o motivo legível.

    Motivos: 'ok', 'limit' (limite do dia/total atingido), 'insufficient'
    (saldo menor que o preço) ou 'loading' (o jogo ainda carregou o extrato:
    o botão nasce bloqueado com 'Saldo insuficiente' mesmo com saldo).
    """
    if not isinstance(offer, dict):
        return {"available": False, "reason": "loading", "label": "indisponível"}

    buy = str(offer.get("buy") or "").strip().lower()
    price = _offer_price_int(offer)
    balance = balance if isinstance(balance, int) else _parse_int_text(balance)
    pairs = _limit_pairs(offer.get("limit"))

    if "comprando" in buy:
        return {"available": False, "reason": "loading", "label": "compra em andamento"}

    for used, total in pairs:
        if total > 0 and used >= total:
            return {"available": False, "reason": "limit", "label": "limite atingido"}

    if price is not None and balance is not None and balance < price:
        return {"available": False, "reason": "insufficient", "label": "saldo insuficiente"}

    if offer.get("buyDisabled"):
        # Bloqueado mas o saldo paga e o limite não estourou: carga da aba.
        if "insuficien" in buy:
            return {"available": True, "reason": "loading", "label": "carregando"}
        return {"available": False, "reason": "unavailable",
                "label": offer.get("buy") or "indisponível"}

    return {"available": True, "reason": "ok", "label": "disponível"}


def _shop_is_settled(data: dict) -> bool:
    """
    A loja só é confiável depois que o saldo chega do servidor.

    No jogo o botão Comprar nasce desabilitado com "Saldo insuficiente" enquanto
    o extrato não carregou (rl = 0). Ler nesse instante mostra tudo indisponível.
    """
    if not data or not data.get("found"):
        return False

    offers = data.get("offers") or []
    if not offers:
        return bool(data.get("empty"))

    balance = _parse_int_text(data.get("balance"))

    for offer in offers:
        buy = str(offer.get("buy") or "").strip().lower()
        price = _offer_price_int(offer)

        if "comprando" in buy:
            return False

        # Botão bloqueado por saldo, mas o saldo lido paga o preço: o jogo ainda
        # não processou o extrato -> estado transitório.
        if offer.get("buyDisabled") and "insuficien" in buy:
            if balance is None:
                return False
            if price is not None and balance >= price:
                return False

    return True


async def get_twitch_shop(tab, timeout: float = 12.0) -> dict:
    """
    Lê a aba "Loja" do modal da Twitch (somente leitura, não compra nada).

    Espera a loja estabilizar (saldo + estado dos botões) para não reportar
    ofertas como indisponíveis por causa da carga inicial da aba.

    Retorna:
      {
        found: bool,
        balance, balanceSub,
        offers: [{name, meta, price, limit, buy, buyDisabled}],
        notes: [str],
        empty: bool,
        loading: bool,
        stale: bool
      }
    """
    if not tab:
        return {"found": False}

    if not await open_twitch_modal(tab):
        return {"found": False}

    data: dict = {"found": False}
    deadline = time.monotonic() + timeout

    while True:
        try:
            value = extract_execute_result(await tab.execute_script(_JS_READ_SHOP))
            if isinstance(value, str):
                data = json.loads(value)
            elif isinstance(value, dict):
                data = value
        except Exception:
            data = {"found": False}

        if not data.get("found"):
            break

        if _shop_is_settled(data):
            break

        if time.monotonic() >= deadline:
            break

        await asyncio.sleep(0.5)

    if data.get("found"):
        data["stale"] = not _shop_is_settled(data)

    await close_twitch_modal(tab)
    return data


def format_twitch_shop(shop: dict | None) -> str:
    """Formata a loja da Twitch para exibir no Telegram."""
    if not shop or not shop.get("found"):
        return "Loja da Twitch: não consegui ler a janela da Twitch no jogo."

    balance = (shop.get("balance") or "").strip()
    balance_int = _parse_int_text(balance)
    lines = [f"Loja da Twitch — saldo: {balance or '?'} Streaming Coin"]

    offers = shop.get("offers") or []
    if offers:
        for offer in offers:
            name = (offer.get("name") or "Oferta").strip()
            meta = (offer.get("meta") or "").strip()
            price = (offer.get("price") or "").strip()
            limit = (offer.get("limit") or "").strip()

            line = f"• {name}"
            if meta:
                line += f" ({meta})"
            if price:
                line += f" — {price} SC"
            if limit:
                line += f" · {limit}"

            state = offer_purchase_state(offer, balance_int)
            if not state["available"]:
                # Mantém o texto original do botão do jogo ("Limite atingido").
                label = (offer.get("buy") or "").strip() or state["label"]
                line += f" · ⛔ {label}"
            lines.append(line)
    elif shop.get("empty"):
        lines.append("A loja está vazia no momento.")
    elif shop.get("loading"):
        lines.append("Ainda carregando as ofertas... tente de novo em instantes.")
    else:
        lines.append("Nenhuma oferta disponível no momento.")

    for note in (shop.get("notes") or [])[:2]:
        if note:
            lines.append(f"ℹ️ {note}")

    if shop.get("stale"):
        lines.append(
            "⚠️ A loja ainda estava carregando quando eu li. Toque em Atualizar "
            "antes de decidir — o botão pode estar bloqueado só pela carga."
        )

    return "\n".join(lines)


async def _read_shop_once(tab) -> dict:
    """Lê a loja uma vez, sem abrir/fechar o modal."""
    try:
        value = extract_execute_result(await tab.execute_script(_JS_READ_SHOP))
        if isinstance(value, str):
            return json.loads(value)
        if isinstance(value, dict):
            return value
    except Exception:
        pass
    return {"found": False}


async def _cancel_confirm_modal(tab):
    """Cancela a confirmação nativa do jogo, se estiver aberta."""
    try:
        await tab.execute_script(_JS_CANCEL_PURCHASE)
    except Exception:
        pass


async def _read_purchase_notes(tab) -> list[dict]:
    """Lê os avisos da loja (gravados + ainda visíveis no DOM)."""
    if not tab:
        return []

    try:
        value = extract_execute_result(await tab.execute_script(_JS_READ_NOTES))
        data = json.loads(value) if isinstance(value, str) else (
            value if isinstance(value, dict) else {}
        )
    except Exception:
        return []

    out = []
    for item in list(data.get("notes") or []) + list(data.get("live") or []):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if _is_static_shop_note(text):
            continue
        entry = {
            "text": text,
            "ok": bool(item.get("ok")),
            "bad": bool(item.get("bad")),
            "kind": str(item.get("kind") or "note"),
        }
        if entry not in out:
            out.append(entry)

    return out


# Avisos fixos que a própria aba Loja mostra sempre; nunca decidem a compra.
_STATIC_SHOP_NOTES = (
    "Itens comprados com Streaming Coin",
    "Boost ativa na hora da compra",
)


def _is_static_shop_note(text: str) -> bool:
    low = (text or "").lower()
    if any(marker.lower() in low for marker in _STATIC_SHOP_NOTES):
        return True
    return "carregando" in low


# Textos que o jogo escreve quando a compra deu certo.
_PURCHASE_OK_TEXTS = (
    "ativado",
    "chegou na sua caixa",
    "comprado!",
)

# Textos que o jogo escreve quando recusa a compra (traducao do proprio jogo).
_PURCHASE_BAD_TEXTS = (
    "insuficien",
    "já comprou o máximo",
    "outro percentual",
    "não está mais na loja",
    "twitch está desligada",
    "outra sessão está usando",
    "ainda está carregando",
    "foi devolvida",
    "caçada ou na cidade",
    "sem resposta",
    "não foi possível concluir",
)


def classify_purchase_notes(entries) -> tuple[bool | None, str]:
    """
    Decide o resultado da compra a partir dos avisos do jogo.

    Prioriza a derrota: o jogo escreve o motivo da recusa no mesmo lugar onde
    escreve o sucesso, e um aviso de erro nunca deve virar "compra concluida".
    Retorna (True|False|None, texto_que_decidiu).
    """
    good = ""

    for entry in entries or []:
        if isinstance(entry, dict):
            text = str(entry.get("text") or "").strip()
            ok = bool(entry.get("ok"))
            bad = bool(entry.get("bad"))
        else:
            text = str(entry or "").strip()
            ok = bad = False

        if not text or _is_static_shop_note(text):
            continue

        low = text.lower()

        if any(marker in low for marker in _PURCHASE_BAD_TEXTS) or bad:
            return False, text

        if not good and (ok or any(marker in low for marker in _PURCHASE_OK_TEXTS)):
            good = text

    if good:
        return True, good

    return None, ""


async def _purchase_modal_state(tab) -> dict:
    if not tab:
        return {}
    try:
        value = extract_execute_result(await tab.execute_script(_JS_MODAL_STATE))
        data = json.loads(value) if isinstance(value, str) else (
            value if isinstance(value, dict) else {}
        )
        return data or {}
    except Exception:
        return {}


async def buy_twitch_offer(tab, offer_name: str, expected_price: str,
                           timeout: float = 30.0,
                           screenshot_path: str | None = None) -> dict:
    """
    Compra uma oferta da Loja da Twitch.

    Só é chamada depois da confirmação explícita do usuário no Telegram.
    O fluxo revalida nome/preço/limite antes de clicar em "Confirmar" no jogo e
    guarda os avisos do jogo (`.tw-note`, #log-toasts) para o erro aparecer por
    extenso no Telegram, mesmo que o aviso suma da tela em 2 segundos.

    Em caso de erro o modal da Twitch fica ABERTO no jogo para inspeção.
    """
    if not tab:
        return {"ok": False, "reason": "no_tab"}

    if not await open_twitch_modal(tab):
        return {"ok": False, "reason": "modal"}

    name_js = json.dumps(offer_name or "", ensure_ascii=False)
    price_js = json.dumps(str(expected_price or ""), ensure_ascii=False)
    arm_script = _JS_ARM_PURCHASE.replace("__OFFER_NAME__", name_js).replace(
        "__EXPECTED_PRICE__", price_js
    )
    confirm_script = _JS_CONFIRM_PURCHASE.replace("__OFFER_NAME__", name_js).replace(
        "__EXPECTED_PRICE__", price_js
    )

    result: dict = {"ok": False, "reason": "error", "name": offer_name}

    try:
        # 0) Grava os avisos do jogo antes de qualquer clique.
        try:
            await tab.execute_script(_JS_INSTALL_NOTE_RECORDER)
            await tab.execute_script(_JS_RESET_NOTE_RECORDER)
        except Exception:
            pass

        # 1) Abre a loja, localiza a oferta e arma a confirmação nativa.
        armed = {"ok": False, "reason": "error"}
        deadline = time.monotonic() + 12.0
        while True:
            try:
                value = extract_execute_result(await tab.execute_script(arm_script))
                armed = json.loads(value) if isinstance(value, str) else (
                    value if isinstance(value, dict) else {"ok": False, "reason": "error"}
                )
            except Exception as exc:
                armed = {"ok": False, "reason": "error", "detail": str(exc)}

            if armed.get("ok"):
                break
            if armed.get("reason") == "not_found" and time.monotonic() < deadline:
                await asyncio.sleep(0.5)
                continue
            await _cancel_confirm_modal(tab)
            result = armed
            return result

        # 2) Confirma de fato. Só chega aqui após o OK do usuário.
        try:
            value = extract_execute_result(await tab.execute_script(confirm_script))
            clicked = json.loads(value) if isinstance(value, str) else (
                value if isinstance(value, dict) else {"ok": False, "reason": "error"}
            )
        except Exception as exc:
            clicked = {"ok": False, "reason": "error", "detail": str(exc)}

        if not clicked.get("ok"):
            await _cancel_confirm_modal(tab)
            result = clicked
            return clicked

        # 3) Acompanha o resultado nos avisos e no saldo da loja.
        old_balance = _parse_int_text(armed.get("oldBalance"))
        old_limit = (armed.get("oldLimit") or "").strip()
        old_sig = (
            armed.get("oldNote") or "",
            bool(armed.get("oldNoteOk")),
            bool(armed.get("oldNoteBad")),
        )

        seen_notes: list[dict] = []
        deadline = time.monotonic() + timeout

        while True:
            data = await _read_shop_once(tab)

            for note in await _read_purchase_notes(tab):
                if note not in seen_notes:
                    seen_notes.append(note)

            # O aviso do jogo e a fonte mais confiavel ("Ativado! ...",
            # "Boost se compra numa caçada ou na cidade.", ...).
            verdict, evidence = classify_purchase_notes(seen_notes)
            if verdict is not None:
                result = {
                    "ok": verdict,
                    "reason": "game_note",
                    "name": offer_name,
                    "note": evidence,
                    "notes": seen_notes,
                    "balance": data.get("balance"),
                }
                return result

            new_balance = _parse_int_text(data.get("balance"))

            if data.get("found"):
                for offer in data.get("offers") or []:
                    if (offer.get("name") or "").strip() != offer_name:
                        continue

                    note = (offer.get("note") or "").strip()
                    sig = (note, bool(offer.get("noteOk")), bool(offer.get("noteBad")))
                    new_limit = (offer.get("limit") or "").strip()

                    if note and sig != old_sig:
                        result = {
                            "ok": bool(offer.get("noteOk")) and not bool(offer.get("noteBad")),
                            "reason": "note",
                            "name": offer_name,
                            "note": note,
                            "notes": seen_notes,
                            "balance": data.get("balance"),
                            "limit": new_limit,
                            "price": offer.get("price"),
                        }
                        return result

                    if new_limit and old_limit and new_limit != old_limit:
                        result = {
                            "ok": True,
                            "reason": "limit",
                            "name": offer_name,
                            "note": note,
                            "notes": seen_notes,
                            "balance": data.get("balance"),
                            "limit": new_limit,
                            "price": offer.get("price"),
                        }
                        return result
                    break

            # Sem aviso visivel: o saldo ter caido prova que a compra passou.
            # (Subir de novo so acontece por assistências, nao decide nada.)
            if old_balance is not None and new_balance is not None and new_balance < old_balance:
                result = {
                    "ok": True,
                    "reason": "balance",
                    "name": offer_name,
                    "notes": seen_notes,
                    "balance": data.get("balance"),
                }
                return result

            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.5)

        state = await _purchase_modal_state(tab)
        result = {
            "ok": False,
            "reason": "timeout",
            "name": offer_name,
            "maybe_completed": True,
            "notes": seen_notes,
            "shop_open": bool(state.get("shopOpen")),
            "confirm_open": bool(state.get("confirmOpen")),
            "confirm_text": state.get("confirmText") or "",
        }
        return result
    finally:
        await _cancel_confirm_modal(tab)

        if not result.get("ok"):
            # Mantém a janela da Twitch aberta para ver o aviso na tela.
            if screenshot_path:
                try:
                    await tab.take_screenshot(screenshot_path)
                    result["screenshot"] = screenshot_path
                except Exception:
                    pass
        else:
            await close_twitch_modal(tab)


_PURCHASE_REASONS = {
    "no_tab": "O bot não está rodando no momento.",
    "modal": "Não consegui abrir a janela da Twitch no jogo.",
    "no_tab_ui": "A aba da Loja não foi encontrada no jogo.",
    "not_found": "A oferta saiu da loja. Atualize e tente de novo.",
    "price_changed": "O preço da oferta mudou. Atualize a loja e confirme novamente.",
    "unavailable": "O botão Comprar estava bloqueado no jogo.",
    "no_confirm": "O jogo não abriu a confirmação da compra. Nada foi comprado.",
    "not_open": "A confirmação do jogo já não estava aberta. Nada foi comprado.",
    "mismatch": "A confirmação do jogo não bateu com a oferta escolhida. Nada foi comprado.",
    "error": "Erro ao falar com o jogo. Nada foi comprado.",
    "game_note": "O jogo recusou a compra. Nada foi cobrado.",
    "timeout": "Não consegui confirmar o resultado a tempo. Confira a loja antes de tentar de novo.",
}


def format_twitch_purchase_result(result: dict | None) -> str:
    """Formata o resultado de uma compra para o Telegram."""
    if not result:
        return "⚠️ Compra não realizada: sem resposta do jogo."

    if result.get("ok"):
        lines = ["✅ Compra concluída!"]
        name = (result.get("name") or "").strip()
        if name:
            lines.append(f"Oferta: {name}")
        balance = (result.get("balance") or "").strip()
        if balance:
            lines.append(f"Saldo agora: {balance} Streaming Coin")
        limit = (result.get("limit") or "").strip()
        if limit:
            lines.append(f"Limite: {limit}")
        note = (result.get("note") or "").strip()
        if note:
            lines.append(note)
        return "\n".join(lines)

    reason = (result.get("reason") or "error").strip()
    message = _PURCHASE_REASONS.get(reason, "Não foi possível concluir a compra.")

    notes = []
    for entry in result.get("notes") or []:
        if isinstance(entry, dict):
            text = str(entry.get("text") or "").strip()
        else:
            text = str(entry or "").strip()
        if text and text not in notes and not _is_static_shop_note(text):
            notes.append(text)

    note = (result.get("note") or "").strip()
    buy = (result.get("buy") or "").strip()

    extras = [text for text in notes if text != note]

    lines = ["⚠️ Compra NÃO realizada.", message]

    if buy:
        lines.append(f"Botão no jogo: {buy}")

    if note:
        lines.append(f"⚠️ Aviso do jogo: {note}")

    for extra in extras[:4]:
        lines.append(f"• {extra}")

    body = (result.get("body") or result.get("confirm_text") or "").strip()
    if body:
        lines.append(f"Confirmação do jogo: {body}")

    detail = (result.get("detail") or "").strip()
    if detail:
        lines.append(f"Detalhe: {detail}")

    if result.get("price"):
        lines.append(f"Preço lido no jogo: {result.get('price')} SC")

    if result.get("shop_open"):
        lines.append("👀 Deixei a janela da Twitch aberta no jogo para você ver o aviso.")

    if reason == "timeout" or result.get("maybe_completed"):
        lines.append("Se o saldo mudou, a compra aconteceu; senão nada foi cobrado.")

    return "\n".join(lines)


# ============================================================
# CHAT (IRC)
# ============================================================

def _irc_chat_loop(channel: str, token: str, nick: str, stop_event: threading.Event):
    """Thread que mantém a presença no chat da Twitch via IRC."""
    global _current_channel, _current_nick, _last_error, _chat_socket

    raw_token = normalize_token(token)
    channel = (channel or "").strip().lower().lstrip("#")

    while not stop_event.is_set():
        sock = None
        try:
            context = ssl.create_default_context()
            sock = socket.create_connection((TWITCH_IRC_HOST, TWITCH_IRC_PORT), timeout=30)
            sock = context.wrap_socket(sock, server_hostname=TWITCH_IRC_HOST)
            sock.settimeout(30)
            _chat_socket = sock

            sock.sendall(f"PASS oauth:{raw_token}\r\n".encode("utf-8"))
            sock.sendall(f"NICK {nick}\r\n".encode("utf-8"))
            sock.sendall(f"JOIN #{channel}\r\n".encode("utf-8"))

            _current_channel = channel
            _current_nick = nick
            _last_error = ""
            print(f"[Twitch Chat] Conectado ao canal #{channel} como {nick}")

            buffer = ""
            last_activity = time.time()
            while not stop_event.is_set():
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    data = b""

                if data:
                    last_activity = time.time()
                    buffer += data.decode("utf-8", errors="replace")
                    while "\r\n" in buffer:
                        line, buffer = buffer.split("\r\n", 1)

                        if line.startswith("PING"):
                            payload = line.split(" ", 1)[1] if " " in line else ":tmi.twitch.tv"
                            sock.sendall(f"PONG {payload}\r\n".encode("utf-8"))
                            continue

                        lowered = line.lower()
                        if ("login authentication failed" in lowered
                                or "login unsuccessful" in lowered
                                or "improperly formatted auth" in lowered):
                            _last_error = "Token recusado pela Twitch no chat (inválido ou expirado)."
                            print(f"[Twitch Chat] {_last_error}")
                            stop_event.set()
                            break
                elif time.time() - last_activity > 320:
                    # Sem PING do servidor há muito tempo: testa a conexão.
                    try:
                        sock.sendall(b"PING :tmi.twitch.tv\r\n")
                        last_activity = time.time()
                    except Exception:
                        break
        except Exception as exc:
            if not stop_event.is_set():
                _last_error = str(exc)
                print(f"[Twitch Chat] Erro: {exc}. Reconectando em 10s...")
                if stop_event.wait(10):
                    break
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            if _chat_socket is sock:
                _chat_socket = None

    print("[Twitch Chat] Thread encerrada.")


def start_twitch_chat(channel: str, token: str, nick: str | None = None) -> bool:
    """
    Inicia a thread do chat da Twitch.

    Se `nick` não for informado, valida o token para descobrir o login.
    """
    global _chat_thread, _chat_stop_event, _current_token, _current_nick, _current_channel

    raw_token = normalize_token(token)
    if not raw_token:
        _set_error("Token da Twitch não configurado.")
        return False

    channel = (channel or "").strip().lstrip("#")
    if not channel:
        _set_error("Nenhum canal da Twitch definido.")
        return False

    if not nick:
        ok, result = validate_token(raw_token)
        if not ok:
            _set_error(result)
            return False
        nick = result

    nick = nick.strip().lstrip("@")
    if not nick:
        _set_error("Não foi possível descobrir o login da Twitch vinculada.")
        return False

    stop_twitch_chat()

    _current_token = raw_token
    _current_nick = nick
    _current_channel = channel.lower()
    _chat_stop_event = threading.Event()
    _chat_thread = threading.Thread(
        target=_irc_chat_loop,
        args=(channel, raw_token, nick, _chat_stop_event),
        daemon=True,
        name="twitch-chat",
    )
    _chat_thread.start()
    return True


def switch_twitch_channel(channel: str) -> bool:
    """Troca o canal mantendo token e nick atuais."""
    global _current_token, _current_nick
    if not _current_token or not _current_nick:
        return False
    return start_twitch_chat(channel, _current_token, _current_nick)


def stop_twitch_chat():
    """Para a thread do chat da Twitch."""
    global _chat_thread, _chat_stop_event, _chat_socket
    if _chat_stop_event:
        _chat_stop_event.set()
    # Fecha o socket para interromper um recv() bloqueado.
    if _chat_socket is not None:
        try:
            _chat_socket.close()
        except Exception:
            pass
        _chat_socket = None
    if _chat_thread and _chat_thread.is_alive():
        _chat_thread.join(timeout=5)
    _chat_thread = None
    _chat_stop_event = None


def is_twitch_chat_running() -> bool:
    return _chat_thread is not None and _chat_thread.is_alive()


def get_current_channel() -> str | None:
    return _current_channel


def get_current_nick() -> str | None:
    return _current_nick


def get_last_error() -> str:
    return _last_error


def _set_error(message: str):
    global _last_error
    _last_error = message
