import asyncio
import json
import re


def _extract_value(result):
    try:
        return result["result"]["result"].get("value")
    except (TypeError, KeyError, AttributeError):
        return result


def _parse_json(result):
    val = _extract_value(result)
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return None
    if isinstance(val, dict):
        return val
    return None


async def is_seasonal_available(tab) -> bool:
    """Verifica se o botão #tab-seasonal ou #seasonal-overlay está presente e visível."""
    if not tab:
        return False
    js = """
    (() => {
        const isVis = (el) => {
            if (!el || el.classList.contains('hidden')) return false;
            const r = el.getBoundingClientRect();
            const s = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
        };
        return isVis(document.getElementById('tab-seasonal')) ||
            isVis(document.getElementById('seasonal-overlay'));
    })()
    """
    try:
        return bool(_extract_value(await tab.execute_script(js)))
    except Exception:
        return False


async def open_seasonal_modal(tab, timeout: float = 5.0) -> bool:
    """Abre #seasonal-modal clicando em #tab-seasonal (fallback: #seasonal-overlay)."""
    if not tab:
        return False
    js_open = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (m && !m.classList.contains('hidden')) {
            return JSON.stringify({ ok: true, already_open: true });
        }
        const tabBtn = document.getElementById('tab-seasonal');
        if (tabBtn && !tabBtn.classList.contains('hidden')) {
            tabBtn.click();
            return JSON.stringify({ ok: true, via: 'tab-seasonal' });
        }
        const ov = document.querySelector('#seasonal-overlay .wbk-row')
            || document.getElementById('seasonal-overlay');
        if (ov && !ov.classList.contains('hidden')) {
            ov.click();
            return JSON.stringify({ ok: true, via: 'seasonal-overlay' });
        }
        return JSON.stringify({ ok: false, error: 'Evento sazonal não encontrado na tela.' });
    })()
    """
    try:
        res = _parse_json(await tab.execute_script(js_open))
    except Exception:
        return False
    if not res or not res.get("ok"):
        return False

    start = asyncio.get_running_loop().time()
    js_check = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) return JSON.stringify({ open: false });
        const ready = !!m.querySelector('.set-navitem');
        return JSON.stringify({ open: true, ready });
    })()
    """
    while True:
        try:
            st = _parse_json(await tab.execute_script(js_check))
        except Exception:
            st = None
        if st and st.get("open") and st.get("ready"):
            return True
        if asyncio.get_running_loop().time() - start >= timeout:
            return bool(st and st.get("open"))
        await asyncio.sleep(0.25)


async def close_seasonal_modal(tab) -> bool:
    """Fecha #seasonal-modal se estiver aberto."""
    if not tab:
        return False
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) return true;
        const btn = m.querySelector('.im-closebtn');
        if (btn) { btn.click(); return true; }
        return false;
    })()
    """
    try:
        return bool(_extract_value(await tab.execute_script(js)))
    except Exception:
        return False


async def select_seasonal_tab(tab, aba_id: str = "pedidos", timeout: float = 3.0) -> bool:
    """Seleciona uma aba dentro de #seasonal-modal via .set-navitem[data-aba=...]."""
    if not tab:
        return False
    safe_aba = json.dumps(aba_id)
    js_click = f"""
    (() => {{
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) return JSON.stringify({{ ok: false, error: 'Modal fechado' }});
        const btn = m.querySelector(`.set-navitem[data-aba=${{{safe_aba}}}]`);
        if (!btn) return JSON.stringify({{ ok: false, error: 'Aba não encontrada' }});
        btn.click();
        return JSON.stringify({{ ok: true }});
    }})()
    """
    try:
        res = _parse_json(await tab.execute_script(js_click))
    except Exception:
        return False
    if not res or not res.get("ok"):
        return False

    start = asyncio.get_running_loop().time()
    while asyncio.get_running_loop().time() - start < timeout:
        js_ready = f"""
        (() => {{
            const m = document.getElementById('seasonal-modal');
            if (!m) return false;
            const onBtn = m.querySelector(`.set-navitem.on[data-aba=${{{safe_aba}}}]`);
            if (!onBtn) return false;
            if ({safe_aba} === 'pedidos') {{
                return !!(m.querySelector('.ss-req.ss-rena') || m.querySelector('.ss-meta-pedintes') || m.querySelector('.hw-sec'));
            }}
            if ({safe_aba} === 'trilha') {{
                return !!(m.querySelector('.ss-trilha') || m.querySelector('.ss-marco'));
            }}
            if ({safe_aba} === 'fases') {{
                return !!(m.querySelector('.ss-fase') || m.querySelector('.hw-sec'));
            }}
            if ({safe_aba} === 'treno') {{
                const t = (m.textContent || '').toLowerCase();
                return t.includes('rota curta') || t.includes('entrega expressa') || t.includes('despachar');
            }}
            return true;
        }})()
        """
        try:
            if bool(_extract_value(await tab.execute_script(js_ready))):
                await asyncio.sleep(0.15)
                return True
        except Exception:
            pass
        await asyncio.sleep(0.2)
    return True


async def _read_renas_dom(tab) -> dict:
    """Lê todos os cards da aba Renas (.ss-req.ss-rena e .ss-meta-pedintes)."""
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) {
            return JSON.stringify({ ok: false, error: 'Modal #seasonal-modal fechado.' });
        }
        const txt = (el, sel) => {
            const n = sel ? el.querySelector(sel) : el;
            return n ? (n.textContent || n.innerText || '').trim() : '';
        };
        const renas = Array.from(m.querySelectorAll('.ss-req.ss-rena')).map(card => {
            const name = card.dataset.rena || txt(card, '.ss-req-top b');
            const stars = card.querySelectorAll('.ss-stars i.on').length;
            const maxStars = card.querySelectorAll('.ss-stars i').length;
            const maxed = card.classList.contains('maxed');
            const btn = card.querySelector('button.btn');
            const canDeliver = !!(btn && !btn.disabled && btn.classList.contains('primary'));
            const lines = Array.from(card.querySelectorAll('.ss-req-line:not(.ss-premio-aviso)'))
                .map(el => (el.textContent || '').trim()).filter(Boolean);
            const notice = txt(card, '.ss-premio-aviso');
            const rewardsReady = Array.from(card.querySelectorAll('button.ss-premio.pode'))
                .map(el => (el.textContent || '').trim()).filter(Boolean);
            return { name, stars, max_stars: maxStars, maxed, can_deliver: canDeliver, lines, notice, rewards_ready: rewardsReady };
        });
        const metaCard = m.querySelector('.ss-req.ss-meta-pedintes');
        let meta = null;
        if (metaCard) {
            const btn = metaCard.querySelector('button.btn');
            meta = {
                name: txt(metaCard, '.ss-req-top b'),
                pct: txt(metaCard, '.ss-fase-tag'),
                can_deliver: !!(btn && !btn.disabled && btn.classList.contains('primary')),
                button_text: btn ? (btn.textContent || '').trim() : '',
                notice: txt(metaCard, '.ss-premio-aviso'),
            };
        }
        const sleighReady = !!m.querySelector('.set-navitem[data-aba="treno"].ss-aba-pronta');
        return JSON.stringify({ ok: true, renas, meta, sleigh_ready: sleighReady });
    })()
    """
    try:
        return _parse_json(await tab.execute_script(js)) or {
            "ok": False,
            "error": "Falha ao ler aba Renas.",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Erro ao ler aba Renas: {exc}"}


async def get_renas_status(
    tab,
    auto_open: bool = True,
    close_after: bool = True,
) -> dict:
    """Abre o modal sazonal na aba Renas e retorna o status estruturado."""
    if not tab:
        return {"ok": False, "error": "Navegador não conectado."}

    opened_here = False
    if auto_open:
        try:
            was_open = bool(_extract_value(await tab.execute_script(
                "(() => { const m = document.getElementById('seasonal-modal'); return !!(m && !m.classList.contains('hidden')); })()"
            )))
        except Exception:
            was_open = False
        if not was_open:
            opened_here = await open_seasonal_modal(tab)
            if not opened_here:
                return {"ok": False, "error": "Não foi possível abrir o evento de Natal."}

    tab_ok = await select_seasonal_tab(tab, "pedidos")
    if not tab_ok:
        if opened_here and close_after:
            await close_seasonal_modal(tab)
        return {"ok": False, "error": "Aba Renas não encontrada no evento atual."}

    data = await _read_renas_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)
    return data


async def deliver_renas(
    tab,
    include_meta: bool = True,
    max_deliveries: int = 20,
    close_after: bool = True,
) -> dict:
    """
    Abre #seasonal-modal -> aba Renas (data-aba="pedidos") e clica em todos os
    botões 'Entregar' habilitados (na ordem exibida). Opcionalmente entrega na
    meta de overflow (.ss-meta-pedintes). Não resgata boosts (.ss-premio.pode)
    automaticamente para não sobrescrever boosts ativos.
    """
    if not tab:
        return {"ok": False, "message": "Navegador não conectado.", "delivered": []}

    opened_here = False
    try:
        was_open = bool(_extract_value(await tab.execute_script(
            "(() => { const m = document.getElementById('seasonal-modal'); return !!(m && !m.classList.contains('hidden')); })()"
        )))
    except Exception:
        was_open = False

    if not was_open:
        opened_here = await open_seasonal_modal(tab)
        if not opened_here:
            return {"ok": False, "message": "Não foi possível abrir o evento de Natal.", "delivered": []}

    if not await select_seasonal_tab(tab, "pedidos"):
        if opened_here and close_after:
            await close_seasonal_modal(tab)
        return {"ok": False, "message": "Aba Renas não encontrada.", "delivered": []}

    delivered = []
    for _ in range(max_deliveries):
        js_click_next = f"""
        (() => {{
            const m = document.getElementById('seasonal-modal');
            if (!m || m.classList.contains('hidden')) return JSON.stringify({{ done: true }});
            const renaCards = Array.from(m.querySelectorAll('.ss-req.ss-rena:not(.maxed)'));
            for (const card of renaCards) {{
                const btn = card.querySelector('button.btn.primary');
                if (btn && !btn.disabled) {{
                    const name = card.dataset.rena || (card.querySelector('.ss-req-top b')?.textContent || '').trim();
                    btn.click();
                    return JSON.stringify({{ done: false, kind: 'rena', name }});
                }}
            }}
            if ({'true' if include_meta else 'false'}) {{
                const metaCard = m.querySelector('.ss-req.ss-meta-pedintes');
                if (metaCard) {{
                    const btn = metaCard.querySelector('button.btn.primary');
                    if (btn && !btn.disabled) {{
                        const name = (metaCard.querySelector('.ss-req-top b')?.textContent || 'Meta').trim();
                        btn.click();
                        return JSON.stringify({{ done: false, kind: 'meta', name }});
                    }}
                }}
            }}
            return JSON.stringify({{ done: true }});
        }})()
        """
        try:
            step = _parse_json(await tab.execute_script(js_click_next))
        except Exception:
            break
        if not step or step.get("done"):
            break

        # Aguarda o servidor confirmar e re-renderizar a aba
        await asyncio.sleep(1.5)
        snapshot = await _read_renas_dom(tab)
        notice = ""
        if step.get("kind") == "rena":
            match = next((r for r in snapshot.get("renas", []) if r.get("name") == step.get("name")), None)
            if match:
                notice = match.get("notice", "")
        elif snapshot.get("meta"):
            notice = snapshot["meta"].get("notice", "")

        delivered.append({
            "kind": step.get("kind"),
            "name": step.get("name"),
            "notice": notice,
        })

        # Se o servidor ainda está confirmando ou houve erro, evita loop apertado
        low_notice = (notice or "").lower()
        if any(k in low_notice for k in ("confirmando", "não foi possível", "encerrou")):
            break

    final_status = await _read_renas_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)

    rewards_ready = []
    for r in final_status.get("renas", []):
        for rw in r.get("rewards_ready", []):
            rewards_ready.append(f"{r.get('name')}: {rw}")

    if delivered:
        msg = f"{len(delivered)} entrega(s) realizada(s)."
    else:
        msg = "Nenhuma entrega disponível no momento (sem saldo ou renas no topo)."

    return {
        "ok": True,
        "delivered": delivered,
        "rewards_ready": rewards_ready,
        "sleigh_ready": bool(final_status.get("sleigh_ready")),
        "status": final_status,
        "message": msg,
    }


def format_renas_status(data: dict) -> str:
    """Formata o status da aba Renas em Markdown para Telegram."""
    if not data.get("ok"):
        return f"ℹ️ {data.get('error', 'Indisponível.')}"

    lines = []
    renas = data.get("renas", [])
    if not renas:
        lines.append("_Nenhuma rena exibida no momento._")
    else:
        for r in renas:
            stars = "★" * r.get("stars", 0) + "☆" * max(0, r.get("max_stars", 5) - r.get("stars", 0))
            badge = " ✅" if r.get("maxed") else (" 🟢" if r.get("can_deliver") else "")
            lines.append(f"• *{r.get('name')}* `{stars}`{badge}")
            for ln in r.get("lines", [])[:1]:
                lines.append(f"   _{ln}_")
            if r.get("rewards_ready"):
                lines.append(f"   🎁 Prêmio disponível: {', '.join(r['rewards_ready'])}")

    meta = data.get("meta")
    if meta:
        st = f"🟢 {meta['button_text']}" if meta.get("can_deliver") else "⚪ indisponível"
        lines.append(f"\n⚡ *{meta.get('name') or 'Para-raios'}* ({meta.get('pct') or '?'}): {st}")

    if data.get("sleigh_ready"):
        lines.append("\n🛷 *Trenó pronto para recolher!*")

    return "\n".join(lines)


async def _ensure_seasonal_tab(tab, aba_id: str, auto_open: bool = True):
    """Garante que #seasonal-modal esteja aberto na aba desejada. Retorna (ok, opened_here, error)."""
    if not tab:
        return False, False, "Navegador não conectado."
    opened_here = False
    if auto_open:
        try:
            was_open = bool(_extract_value(await tab.execute_script(
                "(() => { const m = document.getElementById('seasonal-modal'); return !!(m && !m.classList.contains('hidden')); })()"
            )))
        except Exception:
            was_open = False
        if not was_open:
            opened_here = await open_seasonal_modal(tab)
            if not opened_here:
                return False, False, "Não foi possível abrir o evento de Natal."
    if not await select_seasonal_tab(tab, aba_id):
        if opened_here:
            await close_seasonal_modal(tab)
        return False, False, f"Aba '{aba_id}' não encontrada no evento atual."
    return True, opened_here, ""


# ================================================================
# TRILHA DO ESPÍRITO (data-aba="trilha")
# ================================================================

async def _read_trilha_dom(tab) -> dict:
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) {
            return JSON.stringify({ ok: false, error: 'Modal #seasonal-modal fechado.' });
        }
        const progress = (m.querySelector('.hw-meta-top b')?.textContent || '').trim();
        const nextTxt = (m.querySelector('.hw-meta-top span')?.textContent || '').trim();
        const steps = Array.from(m.querySelectorAll('.ss-req.ss-marco')).map((card, idx) => {
            const name = (card.querySelector('.ss-req-top b')?.textContent || '').trim();
            const req = (card.querySelector('.ss-req-line:not(.ss-premio-aviso)')?.textContent || '').trim();
            const notice = (card.querySelector('.ss-premio-aviso')?.textContent || '').trim();
            const badge = (card.querySelector('.ss-premio')?.textContent || '').trim();
            const btn = card.querySelector('button.btn');
            const canClaim = !!(btn && !btn.disabled && btn.classList.contains('primary'));
            return {
                index: idx + 1,
                name,
                req,
                notice,
                badge,
                claimed: card.classList.contains('feito'),
                can_claim: canClaim,
            };
        });
        return JSON.stringify({ ok: true, progress, next_txt: nextTxt, steps });
    })()
    """
    try:
        return _parse_json(await tab.execute_script(js)) or {
            "ok": False,
            "error": "Falha ao ler Trilha do Espírito.",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Erro ao ler Trilha do Espírito: {exc}"}


async def get_trilha_status(tab, auto_open: bool = True, close_after: bool = True) -> dict:
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "trilha", auto_open=auto_open)
    if not ok:
        return {"ok": False, "error": err}
    data = await _read_trilha_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)
    return data


async def claim_trilha_rewards(tab, max_claims: int = 20, close_after: bool = True) -> dict:
    """Resgata todos os prêmios liberados na aba Trilha do Espírito."""
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "trilha", auto_open=True)
    if not ok:
        return {"ok": False, "claimed": [], "message": err}

    claimed = []
    for _ in range(max_claims):
        js_next = """
        (() => {
            const m = document.getElementById('seasonal-modal');
            if (!m || m.classList.contains('hidden')) return JSON.stringify({ done: true });
            const cards = Array.from(m.querySelectorAll('.ss-req.ss-marco'));
            for (const card of cards) {
                const btn = card.querySelector('button.btn.primary');
                if (btn && !btn.disabled) {
                    const name = (card.querySelector('.ss-req-top b')?.textContent || '').trim();
                    btn.click();
                    return JSON.stringify({ done: false, name });
                }
            }
            return JSON.stringify({ done: true });
        })()
        """
        try:
            step = _parse_json(await tab.execute_script(js_next))
        except Exception:
            break
        if not step or step.get("done"):
            break

        await asyncio.sleep(1.5)
        snap = await _read_trilha_dom(tab)
        match = next((s for s in snap.get("steps", []) if s.get("name") == step.get("name")), None)
        notice = match.get("notice", "") if match else ""
        claimed.append({"name": step.get("name"), "notice": notice})

        if notice and any(k in notice.lower() for k in ("não foi possível", "encerrou", "ainda não chegou")):
            break

    final_status = await _read_trilha_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)

    msg = f"{len(claimed)} prêmio(s) resgatado(s)." if claimed else "Nenhum prêmio liberado na Trilha do Espírito."
    return {"ok": True, "claimed": claimed, "status": final_status, "message": msg}


def format_trilha_status(data: dict) -> str:
    if not data.get("ok"):
        return f"ℹ️ {data.get('error', 'Indisponível.')}"
    lines = []
    if data.get("progress"):
        lines.append(f"✨ *{data['progress']}*")
    if data.get("next_txt"):
        lines.append(f"_{data['next_txt']}_")
    steps = data.get("steps", [])
    ready = [s for s in steps if s.get("can_claim")]
    done = [s for s in steps if s.get("claimed")]
    lines.append(f"📊 Marcos: *{len(done)}/{len(steps)}* concluídos · *{len(ready)}* pronto(s) para resgatar")
    for s in ready[:10]:
        lines.append(f"• 🟢 *{s.get('name')}* ({s.get('req')})")
    if not ready:
        pending = [s for s in steps if not s.get("claimed")][:3]
        for s in pending:
            lines.append(f"• ⚪ {s.get('name')} — {s.get('badge') or s.get('req')}")
    return "\n".join(lines)


# ================================================================
# FILHOS DO DRAGÃO (data-aba="fases")
# ================================================================

async def _read_filhos_dom(tab) -> dict:
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) {
            return JSON.stringify({ ok: false, error: 'Modal #seasonal-modal fechado.' });
        }
        const fases = Array.from(m.querySelectorAll('.ss-req.ss-fase')).map(card => {
            const name = (card.querySelector('.ss-req-top b')?.textContent || '').trim();
            const tag = (card.querySelector('.ss-fase-tag')?.textContent || '').trim();
            const lines = Array.from(card.querySelectorAll('.ss-req-line:not(.ss-premio-aviso)'))
                .map(el => (el.textContent || '').trim()).filter(Boolean);
            const notice = (card.querySelector('.ss-premio-aviso')?.textContent || '').trim();
            const btn = card.querySelector('button.btn');
            const isCurrent = card.classList.contains('current');
            const canFight = !!(isCurrent && btn && !btn.disabled && btn.classList.contains('primary'));
            return {
                name,
                tag,
                state: isCurrent ? 'current' : card.classList.contains('done') ? 'done' : 'future',
                won: card.classList.contains('ss-fase-venceu'),
                lines,
                notice,
                can_fight: canFight,
                button_text: btn ? (btn.textContent || '').trim() : '',
            };
        });
        return JSON.stringify({ ok: true, fases });
    })()
    """
    try:
        return _parse_json(await tab.execute_script(js)) or {
            "ok": False,
            "error": "Falha ao ler Filhos do Dragão.",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Erro ao ler Filhos do Dragão: {exc}"}


async def get_filhos_status(tab, auto_open: bool = True, close_after: bool = True) -> dict:
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "fases", auto_open=auto_open)
    if not ok:
        return {"ok": False, "error": err}
    data = await _read_filhos_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)
    return data


async def start_filho_boss(tab, close_on_fail: bool = True) -> dict:
    """
    Abre #seasonal-modal -> aba Filhos do dragão (data-aba="fases"),
    verifica o boss atual (.ss-fase.current) e clica em 'Enfrentar' se habilitado.
    """
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "fases", auto_open=True)
    if not ok:
        return {"ok": False, "message": err}

    status = await _read_filhos_dom(tab)
    current = next((f for f in status.get("fases", []) if f.get("state") == "current"), None)
    if not current:
        if opened_here and close_on_fail:
            await close_seasonal_modal(tab)
        return {
            "ok": False,
            "message": "Nenhum filho do dragão está na cidade agora.",
            "status": status,
        }
    if not current.get("can_fight"):
        if opened_here and close_on_fail:
            await close_seasonal_modal(tab)
        return {
            "ok": False,
            "message": f"{current.get('name')}: {current.get('button_text') or 'Indisponível para enfrentar agora.'}",
            "status": status,
        }

    js_click = """
    (() => {
        const btn = document.querySelector('#seasonal-modal .ss-req.ss-fase.current button.btn.primary');
        if (!btn || btn.disabled) return JSON.stringify({ ok: false, error: 'Botão Enfrentar indisponível.' });
        btn.click();
        return JSON.stringify({ ok: true });
    })()
    """
    try:
        clicked = _parse_json(await tab.execute_script(js_click))
    except Exception as exc:
        if opened_here and close_on_fail:
            await close_seasonal_modal(tab)
        return {"ok": False, "message": f"Erro ao clicar em Enfrentar: {exc}", "status": status}

    if not clicked or not clicked.get("ok"):
        if opened_here and close_on_fail:
            await close_seasonal_modal(tab)
        return {"ok": False, "message": (clicked or {}).get("error") or "Falha ao iniciar luta.", "status": status}

    await asyncio.sleep(1.5)
    after = await _read_filhos_dom(tab)
    if not after.get("ok"):
        # Modal fechou automaticamente — sinal esperado de entrada no boss (Kye -> Q3())
        return {
            "ok": True,
            "boss_name": current.get("name"),
            "message": f"Luta iniciada contra *{current.get('name')}*!",
            "status": status,
        }

    cur_after = next((f for f in after.get("fases", []) if f.get("state") == "current"), None)
    notice = cur_after.get("notice", "") if cur_after else ""
    if opened_here and close_on_fail:
        await close_seasonal_modal(tab)
    if notice:
        return {
            "ok": False,
            "boss_name": current.get("name"),
            "message": f"Não foi possível enfrentar *{current.get('name')}*: {notice}",
            "status": after,
        }
    return {
        "ok": True,
        "boss_name": current.get("name"),
        "message": f"Comando enviado para enfrentar *{current.get('name')}*.",
        "status": after,
    }


def format_filhos_status(data: dict) -> str:
    if not data.get("ok"):
        return f"ℹ️ {data.get('error', 'Indisponível.')}"
    lines = []
    for f in data.get("fases", []):
        if f.get("state") == "current":
            icon = "🟢" if f.get("can_fight") else "🟡"
        elif f.get("state") == "done":
            icon = "✅" if f.get("won") else "⛔"
        else:
            icon = "⏳"
        lines.append(f"• {icon} *{f.get('name')}* — _{f.get('tag')}_")
        if f.get("state") == "current":
            for ln in f.get("lines", [])[:2]:
                lines.append(f"   {ln}")
            if f.get("notice"):
                lines.append(f"   ⚠️ {f['notice']}")
    return "\n".join(lines) if lines else "_Nenhuma fase encontrada._"


# ================================================================
# TRENÓ / A GRANDE ENTREGA (data-aba="treno")
# ================================================================
#
# A aba Trenó mostra 3 rotas (curta/média/longa), cada uma com duração,
# Espírito estimado e um botão "Despachar", além da Entrega Expressa
# (1 voo/dia, botão "Voar"). A leitura é feita pelo texto dos cards —
# nome da rota, duração e Espírito — e não por classes CSS, para não
# quebrar se o jogo renomear as classes internas do modal.

_TRENO_ROUTE_RE = re.compile(r"rota\s+(curta|m[ée]dia|longa)", re.IGNORECASE)
_TRENO_DURATION_H_RE = re.compile(r"(\d+)\s*h(?:\s*(\d+)\s*min)?", re.IGNORECASE)
_TRENO_DURATION_MIN_RE = re.compile(r"(\d+)\s*min", re.IGNORECASE)
_TRENO_ESPIRITO_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s+de\s+Esp[íi]rito", re.IGNORECASE)


def _treno_route_key(name: str) -> str:
    """Normaliza 'Rota média' -> 'media' (sem acento, minúsculo)."""
    m = _TRENO_ROUTE_RE.search(name or "")
    raw = (m.group(1) if m else (name or "")).lower()
    return raw.replace("é", "e").strip()


def parse_treno_duration_minutes(text: str) -> int | None:
    """'1 h 36 min' -> 96; '45 min' -> 45; sem duração -> None."""
    if not text:
        return None
    m = _TRENO_DURATION_H_RE.search(text)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    m = _TRENO_DURATION_MIN_RE.search(text)
    if m:
        return int(m.group(1))
    return None


def parse_treno_espirito(text: str) -> float | None:
    """'Traz cerca de 20 de Espírito.' -> 20.0"""
    if not text:
        return None
    m = _TRENO_ESPIRITO_RE.search(text)
    if not m:
        return None
    return float(m.group(1).replace(",", "."))


def enrich_treno_route(route: dict) -> dict:
    """Completa uma rota lida do DOM com minutos, Espírito e Espírito/hora."""
    out = dict(route)
    text = out.get("text") or ""
    out["key"] = _treno_route_key(out.get("name") or text)
    if not out.get("name"):
        m = _TRENO_ROUTE_RE.search(text)
        out["name"] = f"Rota {m.group(1).lower()}" if m else "Rota"
    out["minutes"] = parse_treno_duration_minutes(text)
    out["espirito"] = parse_treno_espirito(text)
    if out["minutes"] and out["espirito"] is not None:
        out["espirito_per_hour"] = round(out["espirito"] / (out["minutes"] / 60), 2)
    else:
        out["espirito_per_hour"] = None
    out["can_dispatch"] = bool(out.get("can_dispatch"))
    return out


def choose_best_treno_route(routes: list[dict]) -> dict | None:
    """
    Rota despachável mais eficiente (maior Espírito/hora).

    Empate de eficiência: fica a que traz mais Espírito no total;
    persistindo o empate, a mais curta (libera o trenó antes).
    A Entrega Expressa não entra aqui: é 1 voo/dia sem duração,
    então não é comparável por Espírito/hora.
    """
    candidates = [
        r for r in (routes or [])
        if r.get("can_dispatch") and r.get("minutes") and r.get("espirito_per_hour") is not None
    ]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda r: (r["espirito_per_hour"], r.get("espirito") or 0, -r["minutes"]),
    )


def _format_treno_minutes(minutes: int | None) -> str:
    if not minutes:
        return "?"
    h, m = divmod(int(minutes), 60)
    return f"{h}h{m:02d}" if h else f"{m}min"


async def _read_treno_dom(tab) -> dict:
    """
    Lê a aba Trenó pelo texto: para cada botão 'Despachar', sobe até o
    menor ancestral que contém uma única rota (o card daquela rota).
    """
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) {
            return JSON.stringify({ ok: false, error: 'Modal #seasonal-modal fechado.' });
        }
        const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
        const modalText = norm(m.textContent);
        const header = modalText.match(/Renas puxando o trenó:\\s*(\\d+).*?\\+(\\d+)%/i);

        const cardTextFor = (btn, routeRe) => {
            let el = btn;
            for (let i = 0; i < 8 && el && el !== m; i++) {
                el = el.parentElement;
                if (!el) break;
                const t = norm(el.textContent);
                const hits = t.match(routeRe) || [];
                if (hits.length === 1 && /Espírito/i.test(t)) return t;
                if (hits.length > 1) break;
            }
            return '';
        };

        const buttons = Array.from(m.querySelectorAll('button'));
        const routes = [];
        for (const btn of buttons) {
            if (!/^despachar/i.test(norm(btn.textContent))) continue;
            const text = cardTextFor(btn, /rota\\s+(curta|média|longa)/gi);
            const nameMatch = text.match(/rota\\s+(curta|média|longa)/i);
            routes.push({
                name: nameMatch ? ('Rota ' + nameMatch[1].toLowerCase()) : '',
                text,
                can_dispatch: !btn.disabled,
                button_text: norm(btn.textContent),
            });
        }

        let expressa = null;
        // 'Voar' quando o voo do dia está disponível; depois de voar (ou
        // com o progresso do dia) o botão vira 'Ver' ("Hoje: N passos,
        // M de Espírito") — verificado no DOM real em 24/12/2026.
        const voarBtn = buttons.find(b => /^(voar|ver)$/i.test(norm(b.textContent)));
        if (voarBtn) {
            let el = voarBtn, text = '';
            for (let i = 0; i < 8 && el && el !== m; i++) {
                el = el.parentElement;
                if (!el) break;
                const t = norm(el.textContent);
                if (/entrega expressa/i.test(t) && !/rota curta/i.test(t)) { text = t; break; }
                if (/rota curta/i.test(t)) break;
            }
            expressa = {
                text,
                can_fly: /^voar/i.test(norm(voarBtn.textContent)) && !voarBtn.disabled,
                button_text: norm(voarBtn.textContent),
            };
        }

        const repairs = buttons
            .filter(b => /^consertar/i.test(norm(b.textContent)))
            .map(b => ({ text: norm(b.textContent), can_repair: !b.disabled }));

        const collectBtn = buttons.find(b => /^(recolher|coletar|receber)/i.test(norm(b.textContent)));
        const returned = modalText.match(/voltou com\s+([\d.,]+)\s+de\s+Espírito/i);
        const progressLines = modalText
            .split(/(?<=[.!])\\s+/)
            .filter(t => /(em rota|voltando|retorna|tempo restante|pronto para recolher|chega em|volta em|voltou com)/i.test(t))
            .slice(0, 4);

        return JSON.stringify({
            ok: true,
            renas: header ? parseInt(header[1], 10) : null,
            bonus_pct: header ? parseInt(header[2], 10) : null,
            routes,
            expressa,
            repairs,
            can_collect: !!(collectBtn && !collectBtn.disabled),
            collect_text: collectBtn ? norm(collectBtn.textContent) : '',
            returned_espirito: returned ? parseFloat(returned[1].replace(',', '.')) : null,
            progress_lines: progressLines,
            sleigh_ready: !!m.querySelector('.set-navitem[data-aba="treno"].ss-aba-pronta'),
        });
    })()
    """
    try:
        data = _parse_json(await tab.execute_script(js)) or {
            "ok": False,
            "error": "Falha ao ler aba Trenó.",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Erro ao ler aba Trenó: {exc}"}

    if data.get("ok"):
        data["routes"] = [enrich_treno_route(r) for r in data.get("routes", [])]
        best = choose_best_treno_route(data["routes"])
        data["best_route"] = best
        data["can_dispatch"] = best is not None
        if data.get("expressa"):
            data["expressa"]["espirito"] = parse_treno_espirito(data["expressa"].get("text") or "")
    return data


async def get_treno_status(tab, auto_open: bool = True, close_after: bool = True) -> dict:
    """Abre o modal sazonal na aba Trenó e retorna rotas + rota mais eficiente."""
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "treno", auto_open=auto_open)
    if not ok:
        return {"ok": False, "error": err}
    data = await _read_treno_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)
    return data


# --- Carga do trenó ("Carregar o trenó") -----------------------------------
# Clicar em Despachar numa rota NÃO despacha: abre a tela de carga, com
# presentes de peso (oz) e valor (Espírito) variáveis a cada entrega, um
# cap de peso e a "melhor possível" de carga. A "Arrumação automática"
# despacha direto com ×1,2, mas é subótima de propósito: otimizando os
# presentes (knapsack) sem estourar o cap dá pra passar disso — por isso
# ela NUNCA é usada aqui. Clicar num presente NÃO o coloca no trenó:
# só arrastando até ele (verificado no DOM real em 24/12/2026).

_TRENO_CARGO_ITEM_RE = re.compile(
    r"Voc[êe] v[êe]\s+(.+?)\.\s*Pesa\s+([\d.,]+)\s*oz\.\s*Vale\s+([\d.,]+)\s+de\s+Esp[íi]rito",
    re.IGNORECASE,
)
_TRENO_CARGO_WEIGHT_RE = re.compile(r"([\d.,]+)\s*oz", re.IGNORECASE)
_TRENO_CARGO_CAP_RE = re.compile(r"([\d.,]+)\s*/\s*([\d.,]+)\s*oz", re.IGNORECASE)
_TRENO_CARGO_LOAD_RE = re.compile(
    r"Carga:\s*([\d.,]+)\s+de\s+Esp[íi]rito\s*\(a melhor poss[íi]vel:\s*([\d.,]+)\)",
    re.IGNORECASE,
)


def _parse_br_number(text) -> float | None:
    if text is None:
        return None
    s = str(text).strip().replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def parse_treno_cargo_item_text(text: str) -> dict | None:
    """'Você vê um saco de presentes. Pesa 44,00 oz. Vale 8 de Espírito.'"""
    m = _TRENO_CARGO_ITEM_RE.search(text or "")
    if not m:
        return None
    return {
        "name": m.group(1).strip(),
        "weight_oz": _parse_br_number(m.group(2)),
        "espirito": _parse_br_number(m.group(3)),
    }


def optimize_treno_cargo(items: list[dict], cap_oz: float) -> dict:
    """
    Knapsack 0/1: combinação de presentes com mais Espírito sem passar
    do cap. Empate: menor peso total. Pesos escalados x100 (centésimos
    de oz) para o DP inteiro.
    """
    usable = [
        it for it in items
        if it.get("weight_oz") is not None and it.get("espirito") is not None
        and it["weight_oz"] <= cap_oz
    ]
    cap = int(round(cap_oz * 100))
    # dp[peso] = (espirito, indices)
    dp: dict[int, tuple[float, tuple[int, ...]]] = {0: (0.0, ())}
    for idx, item in enumerate(usable):
        w = int(round(item["weight_oz"] * 100))
        v = item["espirito"]
        for used, (value, chosen) in list(dp.items())[::-1]:
            new_used = used + w
            if new_used > cap:
                continue
            new_value = value + v
            current = dp.get(new_used)
            if current is None or new_value > current[0]:
                dp[new_used] = (new_value, chosen + (idx,))
    best_weight, (best_value, best_idx) = max(
        dp.items(), key=lambda kv: (kv[1][0], -kv[0])
    )
    chosen = [usable[i] for i in best_idx]
    return {
        "chosen": chosen,
        "total_weight_oz": best_weight / 100,
        "total_espirito": best_value,
        "cap_oz": cap_oz,
    }


_TRENO_CARGO_JS_HELPERS = """
        const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
        const isVis = (el) => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const st = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
        };
        // DOM real (24/12/2026): a tela de carga fica FORA do
        // #seasonal-modal (que fica oculto), em DIV.im-card.tc-card.
        const findCargoModal = () => {
            const card = document.querySelector('.tc-card');
            if (card && isVis(card)) return card;
            let best = null;
            for (const el of document.querySelectorAll('div, section, dialog')) {
                if (!isVis(el)) continue;
                const t = norm(el.textContent);
                if (!/carregar o trenó/i.test(t) || !/arrumação automática/i.test(t)) continue;
                if (!best || t.length < norm(best.textContent).length) best = el;
            }
            return best;
        };
        const pointerOpts = (x, y, buttons) => ({
            bubbles: true, cancelable: true, clientX: x, clientY: y,
            pointerId: 1, pointerType: 'mouse', button: 0, buttons,
        });
        const centerOf = (el) => {
            const r = el.getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2];
        };
"""


async def _read_treno_cargo_dom(tab) -> dict:
    """
    Lê a tela "Carregar o trenó" (.tc-card): cap, carga atual/melhor
    possível e os presentes (img.tc-item, data-uid, nome no alt).

    Peso/Espírito não estão nos atributos: vêm do tooltip .tc-msg
    ("Você vê X. Pesa N oz. Vale M de Espírito"), disparado por hover
    sintético com PointerEvent — MouseEvent não dispara (a delegação
    no document escuta pointermove). A leitura é síncrona: hover e
    leitura do tooltip no mesmo script, sem espera.
    """
    js = """
    (() => {
""" + _TRENO_CARGO_JS_HELPERS + """
        const modal = findCargoModal();
        if (!modal) return JSON.stringify({ ok: false, cargo_open: false });
        const text = norm(modal.textContent);
        const items = Array.from(modal.querySelectorAll('img.tc-item')).map((el) => {
            const [x, y] = centerOf(el);
            for (const type of ['pointerover', 'pointerenter', 'pointermove']) {
                el.dispatchEvent(new PointerEvent(type, pointerOpts(x, y, 0)));
            }
            const tip = modal.querySelector('.tc-msg');
            return {
                uid: el.dataset.uid ?? '',
                name: norm(el.getAttribute('alt') || ''),
                tooltip: tip ? norm(tip.textContent) : '',
            };
        });
        const dispatchBtn = Array.from(modal.querySelectorAll('button'))
            .find(b => /^despachar/i.test(norm(b.textContent)));
        return JSON.stringify({
            ok: true,
            cargo_open: true,
            text,
            items,
            dispatch_text: dispatchBtn ? norm(dispatchBtn.textContent) : '',
            // Com a carga vazia o botão não usa disabled: aria-disabled.
            dispatch_enabled: !!(dispatchBtn && !dispatchBtn.disabled
                && dispatchBtn.getAttribute('aria-disabled') !== 'true'),
        });
    })()
    """
    try:
        data = _parse_json(await tab.execute_script(js)) or {"ok": False, "cargo_open": False}
    except Exception as exc:
        return {"ok": False, "cargo_open": False, "error": f"Erro ao ler carga do Trenó: {exc}"}
    if not data.get("cargo_open"):
        return data

    text = data.get("text") or ""
    cap_m = _TRENO_CARGO_CAP_RE.search(text)
    data["used_oz"] = _parse_br_number(cap_m.group(1)) if cap_m else None
    data["cap_oz"] = _parse_br_number(cap_m.group(2)) if cap_m else None
    load_m = _TRENO_CARGO_LOAD_RE.search(text)
    data["carga_espirito"] = _parse_br_number(load_m.group(1)) if load_m else None
    data["best_espirito"] = _parse_br_number(load_m.group(2)) if load_m else None

    for pos, item in enumerate(data.get("items", [])):
        uid = str(item.get("uid") or "")
        item["uid"] = uid
        item["idx"] = int(uid) if uid.isdigit() else pos
        parsed = parse_treno_cargo_item_text(item.get("tooltip") or "")
        if parsed:
            item.update({k: v for k, v in parsed.items() if v is not None})
    return data


async def _drag_treno_cargo_item(tab, uid) -> bool:
    """
    Arrasta o presente até o trenó: pointerdown no item, pointermove
    em passos até o centro de img.tc-treno e pointerup — tudo
    disparado no próprio item (disparar no document quebra o handler
    do jogo, que chama target.closest()). Re-busca o elemento pelo
    data-uid a cada arrasto, porque a tela re-renderiza.
    """
    safe_uid = json.dumps(str(uid))
    js = f"""
    (() => {{
""" + _TRENO_CARGO_JS_HELPERS + f"""
        const modal = findCargoModal();
        if (!modal) return false;
        const el = modal.querySelector('img.tc-item[data-uid="' + {safe_uid} + '"]');
        const treno = modal.querySelector('img.tc-treno');
        if (!el || !treno) return false;
        const [x1, y1] = centerOf(el);
        const [x2, y2] = centerOf(treno);
        el.dispatchEvent(new PointerEvent('pointerdown', pointerOpts(x1, y1, 1)));
        for (let i = 1; i <= 10; i++) {{
            el.dispatchEvent(new PointerEvent('pointermove',
                pointerOpts(x1 + (x2 - x1) * i / 10, y1 + (y2 - y1) * i / 10, 1)));
        }}
        el.dispatchEvent(new PointerEvent('pointerup', pointerOpts(x2, y2, 0)));
        return true;
    }})()
    """
    try:
        return bool(_extract_value(await tab.execute_script(js)))
    except Exception:
        return False


async def load_optimal_treno_cargo(tab) -> dict:
    """
    Com a tela de carga aberta: lê os presentes, resolve o knapsack e
    arrasta os escolhidos até o trenó (clicar não carrega). Nunca usa
    a arrumação automática. Retorna
    {ok, chosen, total_weight_oz, total_espirito, cap_oz, best_espirito}
    ou {ok: False, error} sem despachar nada.
    """
    cargo = await _read_treno_cargo_dom(tab)
    if not cargo.get("cargo_open"):
        return {"ok": False, "error": cargo.get("error") or "Tela de carga do trenó não abriu."}
    if cargo.get("cap_oz") is None:
        return {"ok": False, "error": "Não consegui ler o cap de peso da carga."}
    items = cargo.get("items", [])
    unread = [it for it in items if it.get("weight_oz") is None or it.get("espirito") is None]
    if not items or unread:
        names = ", ".join(it.get("name") or f"item {it.get('idx')}" for it in unread) or "nenhum presente lido"
        return {"ok": False, "error": f"Não consegui ler peso/Espírito de: {names}. Não vou usar a arrumação automática."}

    plan = optimize_treno_cargo(items, cargo["cap_oz"])
    if not plan["chosen"]:
        return {"ok": False, "error": "Nenhum presente cabe no cap da carga."}

    used_before = cargo.get("used_oz") or 0.0
    for item in plan["chosen"]:
        uid = item.get("uid", item.get("idx"))
        loaded = False
        # Um arrasto pode se perder na re-renderização da tela;
        # tenta de novo conferindo o cap usado depois de cada um.
        for _attempt in range(2):
            await _drag_treno_cargo_item(tab, uid)
            await asyncio.sleep(0.6)
            check = await _read_treno_cargo_dom(tab)
            if (check.get("used_oz") or 0.0) > used_before:
                used_before = check["used_oz"]
                loaded = True
                break
        if not loaded:
            return {
                "ok": False,
                "error": f"Não consegui arrastar '{item.get('name') or uid}' para o trenó.",
                "plan": plan,
            }

    final = await _read_treno_cargo_dom(tab)
    return {
        "ok": True,
        "chosen": plan["chosen"],
        "total_weight_oz": final.get("used_oz", plan["total_weight_oz"]),
        "total_espirito": final.get("carga_espirito", plan["total_espirito"]),
        "cap_oz": cargo["cap_oz"],
        "best_espirito": cargo.get("best_espirito"),
        "dispatch_text": final.get("dispatch_text", ""),
    }


async def _confirm_treno_cargo_dispatch(tab) -> bool:
    """Clica no 'Despachar (×...)' da tela de carga (nunca no automático)."""
    js = """
    (() => {
""" + _TRENO_CARGO_JS_HELPERS + """
        const modal = findCargoModal();
        if (!modal) return false;
        const btn = Array.from(modal.querySelectorAll('button'))
            .find(b => /^despachar/i.test(norm(b.textContent)) && !b.disabled
                && b.getAttribute('aria-disabled') !== 'true');
        if (!btn) return false;
        btn.click();
        return true;
    })()
    """
    try:
        return bool(_extract_value(await tab.execute_script(js)))
    except Exception:
        return False



async def collect_treno(tab) -> dict:
    """
    Recolhe o trenó que voltou (botão 'Recolher o trenó').

    Recolher fecha o modal sazonal (verificado em 24/12/2026), então
    reabre Natal -> Trenó em seguida para o despacho seguinte.
    Retorna {ok, collected, returned_espirito, message}.
    """
    ok, _opened, err = await _ensure_seasonal_tab(tab, "treno", auto_open=True)
    if not ok:
        return {"ok": False, "collected": False, "message": err}
    before = await _read_treno_dom(tab)
    if not before.get("ok"):
        return {"ok": False, "collected": False,
                "message": before.get("error", "Falha ao ler o Trenó.")}
    if not before.get("can_collect"):
        return {"ok": True, "collected": False,
                "message": "Trenó não está pronto para recolher.", "status": before}
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) return false;
        const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
        const btn = Array.from(m.querySelectorAll('button'))
            .find(b => /^recolher/i.test(norm(b.textContent)) && !b.disabled);
        if (!btn) return false;
        btn.click();
        return true;
    })()
    """
    try:
        clicked = bool(_extract_value(await tab.execute_script(js)))
    except Exception as exc:
        return {"ok": False, "collected": False, "message": f"Erro ao recolher: {exc}"}
    if not clicked:
        return {"ok": False, "collected": False,
                "message": "Botão 'Recolher o trenó' não encontrado."}
    await asyncio.sleep(1.0)
    # Recolher fecha o modal: reabre na aba Trenó.
    ok, _opened, err = await _ensure_seasonal_tab(tab, "treno", auto_open=True)
    if not ok:
        return {"ok": False, "collected": True,
                "returned_espirito": before.get("returned_espirito"),
                "message": f"Trenó recolhido, mas não reabri a aba: {err}"}
    after = await _read_treno_dom(tab)
    espirito = before.get("returned_espirito")
    msg = "🛷 Trenó recolhido"
    if espirito is not None:
        msg += f" com {espirito:g} de Espírito"
    msg += "."
    return {"ok": True, "collected": True, "returned_espirito": espirito,
            "message": msg, "status": after}


async def dispatch_best_treno_route(
    tab,
    route_key: str | None = None,
    close_after: bool = True,
) -> dict:
    """
    Despacha a rota mais eficiente disponível (ou a de `route_key`, se dada).

    Não despacha nada se nenhum botão 'Despachar' estiver habilitado
    (trenó em rota, aguardando recolher, evento encerrado etc.).
    A Entrega Expressa ('Voar') fica fora de propósito: é 1x/dia e a
    decisão de gastar o voo é manual.
    """
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "treno", auto_open=True)
    if not ok:
        return {"ok": False, "dispatched": None, "message": err}

    before = await _read_treno_dom(tab)
    if not before.get("ok"):
        if opened_here and close_after:
            await close_seasonal_modal(tab)
        return {"ok": False, "dispatched": None, "message": before.get("error", "Falha ao ler o Trenó."), "status": before}

    # Ciclo completo: se o trenó voltou, recolhe (fecha o modal e
    # reabre na aba) e já despacha a próxima rota na mesma passada.
    collected = None
    if before.get("can_collect"):
        collected = await collect_treno(tab)
        if collected.get("status"):
            before = collected["status"]
        if not collected.get("ok"):
            if opened_here and close_after:
                await close_seasonal_modal(tab)
            return {"ok": False, "dispatched": None,
                    "message": collected.get("message", "Falha ao recolher o trenó."),
                    "status": before, "collected": collected}

    if route_key:
        target = next(
            (r for r in before.get("routes", []) if r.get("key") == route_key and r.get("can_dispatch")),
            None,
        )
    else:
        target = before.get("best_route")

    if not target:
        if opened_here and close_after:
            await close_seasonal_modal(tab)
        if collected and collected.get("collected"):
            msg = collected["message"] + " Nenhuma rota pronta para despachar agora."
        elif before.get("can_collect"):
            msg = "Trenó pronto para recolher — recolha antes de despachar outra rota."
        elif before.get("progress_lines"):
            msg = "Trenó já está em rota: " + " ".join(before["progress_lines"])
        elif route_key:
            msg = f"Rota '{route_key}' não está disponível para despachar agora."
        else:
            msg = "Nenhuma rota pronta para despachar agora."
        return {"ok": bool(collected and collected.get("collected")),
                "dispatched": None, "message": msg, "status": before,
                "collected": collected}

    safe_key = json.dumps(target["key"])
    js_click = f"""
    (() => {{
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) return JSON.stringify({{ ok: false, error: 'Modal fechado.' }});
        const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim()
            .normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();
        for (const btn of Array.from(m.querySelectorAll('button'))) {{
            if (!/^despachar/i.test(norm(btn.textContent)) || btn.disabled) continue;
            let el = btn;
            for (let i = 0; i < 8 && el && el !== m; i++) {{
                el = el.parentElement;
                if (!el) break;
                const t = norm(el.textContent);
                const hits = t.match(/rota\\s+(curta|media|longa)/g) || [];
                if (hits.length === 1) {{
                    if (hits[0].includes({safe_key})) {{
                        btn.click();
                        return JSON.stringify({{ ok: true }});
                    }}
                    break;
                }}
                if (hits.length > 1) break;
            }}
        }}
        return JSON.stringify({{ ok: false, error: 'Botão Despachar da rota não encontrado.' }});
    }})()
    """
    try:
        clicked = _parse_json(await tab.execute_script(js_click))
    except Exception as exc:
        if opened_here and close_after:
            await close_seasonal_modal(tab)
        return {"ok": False, "dispatched": None, "message": f"Erro ao despachar: {exc}", "status": before}

    if not clicked or not clicked.get("ok"):
        if opened_here and close_after:
            await close_seasonal_modal(tab)
        return {
            "ok": False,
            "dispatched": None,
            "message": (clicked or {}).get("error") or "Falha ao despachar a rota.",
            "status": before,
        }

    # Clicar na rota abre a tela de carga ("Carregar o trenó"), não
    # despacha direto: otimiza os presentes (knapsack) e confirma.
    # A arrumação automática (×1,2) nunca é usada.
    await asyncio.sleep(1.0)
    cargo_result = None
    cargo = await _read_treno_cargo_dom(tab)
    if cargo.get("cargo_open"):
        cargo_result = await load_optimal_treno_cargo(tab)
        if not cargo_result.get("ok"):
            if opened_here and close_after:
                await close_seasonal_modal(tab)
            return {
                "ok": False,
                "dispatched": None,
                "message": "🛷 " + cargo_result.get("error", "Falha ao carregar o trenó."),
                "status": before,
                "cargo": cargo_result,
            }
        if not await _confirm_treno_cargo_dispatch(tab):
            if opened_here and close_after:
                await close_seasonal_modal(tab)
            return {
                "ok": False,
                "dispatched": None,
                "message": "🛷 Carga otimizada montada, mas o botão Despachar da tela de carga não respondeu.",
                "status": before,
                "cargo": cargo_result,
            }
        await asyncio.sleep(1.5)

    after = await _read_treno_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)

    label = (
        f"*{target['name']}* ({_format_treno_minutes(target.get('minutes'))}, "
        f"~{target.get('espirito'):g} de Espírito, "
        f"{str(target.get('espirito_per_hour')).replace('.', ',')}/h)"
    )
    verified = False
    if after.get("ok"):
        same = next((r for r in after.get("routes", []) if r.get("key") == target["key"]), None)
        enabled_before = sum(1 for r in before.get("routes", []) if r.get("can_dispatch"))
        enabled_after = sum(1 for r in after.get("routes", []) if r.get("can_dispatch"))
        verified = bool(
            (same and not same.get("can_dispatch"))
            or enabled_after < enabled_before
            or after.get("progress_lines")
        )
    msg = f"🛷 Rota despachada: {label}." if verified else f"🛷 Comando de despacho enviado: {label}."
    if collected and collected.get("collected"):
        msg = collected["message"] + " " + msg
    if cargo_result and cargo_result.get("ok"):
        msg += (
            f" Carga otimizada: {cargo_result['total_espirito']:g} de Espírito "
            f"({cargo_result['total_weight_oz']:g}/{cargo_result['cap_oz']:g} oz)."
        )
    return {"ok": True, "dispatched": target, "verified": verified, "message": msg,
            "status": after, "cargo": cargo_result, "collected": collected}


def format_treno_status(data: dict) -> str:
    """Formata o status da aba Trenó em Markdown para Telegram."""
    if not data.get("ok"):
        return f"ℹ️ {data.get('error', 'Indisponível.')}"

    lines = []
    if data.get("renas") is not None:
        bonus = f" (+{data['bonus_pct']}% de Espírito nas rotas)" if data.get("bonus_pct") else ""
        lines.append(f"🦌 *{data['renas']} rena(s) puxando o trenó*{bonus}")

    best = data.get("best_route") or {}
    routes = data.get("routes", [])
    if not routes:
        lines.append("_Nenhuma rota exibida no momento._")
    for r in routes:
        icon = "🟢" if r.get("can_dispatch") else "⚪"
        star = " ⭐ *mais eficiente*" if best and r.get("key") == best.get("key") else ""
        per_hour = (
            f" · {str(r['espirito_per_hour']).replace('.', ',')} Espírito/h"
            if r.get("espirito_per_hour") is not None else ""
        )
        espirito = f"~{r['espirito']:g} de Espírito" if r.get("espirito") is not None else "Espírito ?"
        lines.append(
            f"• {icon} *{r.get('name')}* — {_format_treno_minutes(r.get('minutes'))} · {espirito}{per_hour}{star}"
        )

    expressa = data.get("expressa")
    if expressa:
        icon = "🟢" if expressa.get("can_fly") else "⚪"
        espirito = f"até {expressa['espirito']:g} de Espírito" if expressa.get("espirito") is not None else ""
        lines.append(f"• {icon} *Entrega Expressa* (1 voo/dia) {espirito}".rstrip())

    repairs = [r for r in data.get("repairs", []) if r.get("can_repair")]
    if repairs:
        lines.append(f"🔧 Conserto disponível: {', '.join(r['text'] for r in repairs)}")
    if data.get("can_collect"):
        lines.append("\n🛷 *Trenó pronto para recolher!*")
    for ln in data.get("progress_lines", []):
        lines.append(f"⏳ _{ln}_")
    return "\n".join(lines)


class NatalAutoManager:
    """Loop periódico do Natal: auto-entrega das Renas + despacho do Trenó."""

    def __init__(self, bot, action_lock, send_message, interval_seconds: int = 300):
        self.bot = bot
        self.action_lock = action_lock
        self.send_message = send_message
        self.interval_seconds = max(60, int(interval_seconds))
        self.include_meta = True
        # Despacha automaticamente a rota do Trenó mais eficiente
        # (maior Espírito/hora) sempre que houver rota pronta.
        self.include_treno = True
        self.running = False
        self._task: asyncio.Task | None = None
        self.total_deliveries = 0
        self.total_dispatches = 0
        self.last_run_msg = "Nunca executado"
        self.last_treno_msg = "Nunca executado"

    def start(self) -> tuple[bool, str]:
        if self.running and self._task and not self._task.done():
            return False, "Auto-Natal (Renas + Trenó) já está ativo."
        self.running = True
        self._task = asyncio.create_task(self._loop())
        return True, f"Auto-Natal iniciado (Renas + Trenó, a cada {self.interval_seconds // 60} min)."

    async def stop(self) -> tuple[bool, str]:
        if not self.running:
            return False, "Auto-Natal já está parado."
        self.running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        return True, "Auto-Natal parado."

    async def _loop(self):
        try:
            while self.running:
                if self.bot.tab and not self.action_lock.locked():
                    try:
                        async with self.action_lock:
                            res = await deliver_renas(
                                self.bot.tab,
                                include_meta=self.include_meta,
                                close_after=True,
                            )
                            treno_res = None
                            if self.include_treno:
                                treno_res = await dispatch_best_treno_route(
                                    self.bot.tab,
                                    close_after=True,
                                )

                        parts = []
                        delivered = res.get("delivered") or []
                        if delivered:
                            self.total_deliveries += len(delivered)
                            detalhes = "\n".join(
                                f"• *{d['name']}*" + (f": {d['notice']}" if d.get("notice") else "")
                                for d in delivered
                            )
                            self.last_run_msg = f"{len(delivered)} entrega(s)"
                            parts.append(f"🎄 *Natal • Auto-entrega de Renas*\n{detalhes}")
                            if res.get("rewards_ready"):
                                parts.append(
                                    "🎁 *Prêmios de estrela prontos:*\n• "
                                    + "\n• ".join(res["rewards_ready"])
                                )
                        else:
                            self.last_run_msg = res.get("message", "Sem entregas")

                        if treno_res is not None:
                            self.last_treno_msg = treno_res.get("message", "")
                            if treno_res.get("dispatched"):
                                self.total_dispatches += 1
                                parts.append(treno_res["message"])
                            elif (treno_res.get("collected") or {}).get("collected"):
                                parts.append(treno_res["message"])
                            elif (treno_res.get("status") or {}).get("can_collect"):
                                parts.append("🛷 *Trenó pronto para recolher!*")

                        if parts:
                            await self.send_message("\n\n".join(parts))
                    except Exception as exc:
                        self.last_run_msg = f"Erro: {exc}"
                await asyncio.sleep(self.interval_seconds)
        except asyncio.CancelledError:
            pass
